// SPDX-License-Identifier: GPL-3.0-or-later
//! Wideband multi-channel scanner (port of app/wideband.py).
//!
//! Parks a wideband-capable receiver in the middle of a group of profile
//! frequencies; every virtual channel demodulates its own software VFO from
//! the shared raw IQ block and runs its own squelch/classification/WAV
//! recorder state machine. Supports RTL-SDR (rtl_tcp / librtlsdr), Fobos,
//! HackRF and SDRplay raw IQ blocks, multi-receiver sharding and peak mode.
use crate::analysis::{self, AudioWindow, RecordFilter};
use crate::config::{self, AUDIO_CODEC, AUDIO_SR};
use crate::models::{new_id, RecordingInfo};
use crate::recorder::{wav_header, WavWriter};
use crate::scan::{
    path_for, ActiveChannelInfo, ActivityGuard, Engine, ScanItem, ScanTileInfo,
    ACTIVITY_EMIT_MIN_INTERVAL,
};
use crate::tuners::base::{
    is_digital, AudioChunk, SdrDevice, SPECTRUM_HI_DB, SPECTRUM_LO_DB,
};
pub use crate::tuners::base::WidebandSlotEntry;
use crate::tuners::rtltcp::{parse_cu8_iq, Dsp};
use chrono::Utc;
use num_complex::Complex32;
use rustfft::FftPlanner;
use serde_json::{json, Value};
use std::collections::{HashMap, HashSet, VecDeque};
use std::path::PathBuf;
use std::sync::atomic::Ordering;
use std::sync::{Arc, Mutex as StdMutex};
use std::time::{Duration, Instant};

/// Optimistic candidate recording confirm window.
pub const CANDIDATE_CONFIRM_S: f64 = 0.30;
#[allow(dead_code)]
pub const CANDIDATE_WEAK_MIN_S: f64 = 0.78;
#[allow(dead_code)]
pub const CANDIDATE_WEAK_TIMEOUT_S: f64 = 1.30;
/// Hysteresis below `squelch_db` for keeping an already confirmed recording
/// open.  The audio classifier only gates STARTING a channel; once recording,
/// a station that keeps playing stays one file until `hang_ms` after the SNR
/// really drops (mirrors Python `RECORD_HOLD_HYSTERESIS_DB`).
const RECORD_HOLD_HYSTERESIS_DB: f64 = 2.0;
/// Minimum gate-evaluated audio (seconds) before a candidate may confirm;
/// the signal share is measured by audio duration over the whole candidate
/// window rather than a short sliding window of blocks.
pub const CANDIDATE_EVIDENCE_S: f64 = 0.60;
/// A pure tone (CW/beacon/test-tone) is unambiguous and may confirm earlier.
pub const CANDIDATE_TONE_EVIDENCE_S: f64 = 0.08;
/// Extra hold of a tile visit while a confirmed recording is still active.
/// Pending candidates never extend a visit (see [`visit_expired`]).
pub const TILE_BUSY_EXTRA_S: f64 = 20.0;
pub const TILE_BUSY_MARGIN_S: f64 = 5.0;
/// Widest receiver tile allowed (analog passband roll-off margin).
pub const WIDEBAND_MAX_TILE_HZ: f64 = 16_800_000.0;

/// Frequency separation that still belongs to the same wideband signal.
///
/// Narrow channels keep the legacy 0.55× guard so adjacent 12.5 kHz NFM
/// channels stay distinct.  Wide WFM channels (200 kHz) use 0.75×: profile
/// grid points offset ±112.5 kHz from one WFM station are still inside its
/// channel and previously slipped past the 110 kHz guard, causing the same
/// station to be recorded twice.
pub fn channel_guard_hz(bw_hz: f64) -> f64 {
    let bw = bw_hz.max(1000.0);
    if bw >= 100_000.0 {
        bw * 0.75
    } else {
        bw * 0.55
    }
}

/// Tile width (Hz) for a receiver span and a percent setting.
/// percent = 0 keeps the legacy rule (84 % of span capped at 16.8 MHz).
/// percent in 5..=100 uses that share of the CURRENT span, e.g. 84 % of a
/// 50 MHz span = 42 MHz tile, 84 % of a 20 MHz span = 16.8 MHz tile.
pub fn tile_width_for(span_hz: f64, percent: f64) -> f64 {
    let span = span_hz.max(0.0);
    if percent.is_finite() && percent >= 5.0 {
        (span * (percent.min(100.0) / 100.0)).max(200_000.0)
    } else {
        (span * 0.84).min(WIDEBAND_MAX_TILE_HZ).max(200_000.0)
    }
}

/// Tile width currently configured (reads wideband_tile_percent at runtime).
pub fn tile_width_hz(span_hz: f64) -> f64 {
    tile_width_for(span_hz, config::global().wideband_tile_percent())
}

fn round1(x: f64) -> f64 {
    (x * 10.0).round() / 10.0
}

fn is_wideband_driver(driver: &str) -> bool {
    matches!(
        driver.trim().to_lowercase().as_str(),
        "rtltcp" | "rtlsdr" | "fobos" | "hackrf" | "sdrplay" | "mock" | "b200"
    )
}

/// All connected wideband-capable receivers of a device, widest first.
pub fn wideband_slots(device: &Arc<dyn SdrDevice>) -> Vec<WidebandSlotEntry> {
    let mut items: Vec<WidebandSlotEntry> = Vec::new();
    if let Some(entries) = device.wideband_slot_entries() {
        for entry in entries {
            if !entry.connected || entry.role == "uvd" {
                continue;
            }
            if !is_wideband_driver(&entry.source.info().driver) {
                continue;
            }
            items.push(entry);
        }
        items.sort_by(|a, b| {
            let sa = a.source.sample_rate() as i64;
            let sb = b.source.sample_rate() as i64;
            let ka = (-sa, if a.active { 0 } else { 1 }, a.order);
            let kb = (-sb, if b.active { 0 } else { 1 }, b.order);
            ka.cmp(&kb)
        });
        return items;
    }
    if let Some(raw) = device.wideband_raw_source() {
        if is_wideband_driver(&raw.info().driver) {
            items.push(WidebandSlotEntry {
                source: raw,
                slot_key: None,
                active: false,
                connected: true,
                role: String::new(),
                order: 0,
            });
        }
        return items;
    }
    if is_wideband_driver(&device.info().driver) {
        items.push(WidebandSlotEntry {
            source: device.clone(),
            slot_key: None,
            active: false,
            connected: true,
            role: String::new(),
            order: 0,
        });
    }
    items
}

/// Return the raw-IQ device feeding the wideband scanner.
pub fn wideband_source(engine: &Engine) -> Option<Arc<dyn SdrDevice>> {
    wideband_slots(&engine.device)
        .into_iter()
        .next()
        .map(|entry| entry.source)
}

/// Create a scan view for one slot of a MultiDevice receiver set.
pub fn slot_view(
    device: &Arc<dyn SdrDevice>,
    entry: &WidebandSlotEntry,
) -> Option<Arc<dyn SdrDevice>> {
    let key = entry.slot_key?;
    device.wideband_slot_view(key)
}

/// Receiver span in Hz used for a wideband tile.
pub fn wideband_span_hz(source: &Arc<dyn SdrDevice>, engine: &Engine) -> u64 {
    let rate = source.sample_rate() as u64;
    let rate = if rate == 0 {
        engine.device.info().sample_rate
    } else {
        rate
    };
    rate.max(240_000)
}

/// Split a profile plan into wideband shards, one per available dongle.
pub fn plan_slot_shards(
    plan: &[ScanItem],
    slot_spans: &[u64],
    max_channels: usize,
) -> Vec<Vec<ScanItem>> {
    let count = slot_spans.len();
    if count == 0 {
        return Vec::new();
    }
    let mut shards: Vec<Vec<ScanItem>> = vec![Vec::new(); count];
    if plan.is_empty() {
        return shards;
    }
    let usable: Vec<f64> = slot_spans
        .iter()
        .map(|span| tile_width_hz(*span as f64))
        .collect();
    let widest = slot_spans
        .iter()
        .copied()
        .max()
        .unwrap_or(0) as f64;
    let groups = tile_groups(plan, max_channels, widest.round_ties_even() as u64);
    let mut loads = vec![0usize; count];
    for group in groups {
        let freqs: Vec<u64> = group.items.iter().map(|item| item.0).collect();
        let group_span = (*freqs.iter().max().unwrap_or(&0) as f64)
            - (*freqs.iter().min().unwrap_or(&0) as f64);
        let mut eligible: Vec<usize> = (0..count)
            .filter(|&i| group_span <= usable[i])
            .collect();
        if eligible.is_empty() {
            let mut best = 0usize;
            for i in 1..count {
                if slot_spans[i] > slot_spans[best] {
                    best = i;
                }
            }
            eligible.push(best);
        }
        let mut target = eligible[0];
        for &i in &eligible[1..] {
            let better = loads[i] < loads[target]
                || (loads[i] == loads[target] && shards[i].len() < shards[target].len())
                || (loads[i] == loads[target]
                    && shards[i].len() == shards[target].len()
                    && i < target);
            if better {
                target = i;
            }
        }
        loads[target] += group.items.len();
        shards[target].extend(group.items);
    }
    shards
}

/// One receiver tuning tile with one batch of virtual channels.
#[derive(Clone, Debug, PartialEq)]
pub struct WidebandGroup {
    pub center_hz: u64,
    pub items: Vec<ScanItem>,
}

/// One `band_search` profile entry: the receiver is parked with this
/// frequency as LO center and the whole span is searched for any signal.
#[derive(Clone, Debug, PartialEq)]
pub struct BandSearchTile {
    pub freq: u64,
    pub mode: String,
    pub name: Option<String>,
}

/// Tile the plan by full receiver span, then batch channels per tile.
pub fn tile_groups(plan: &[ScanItem], max_channels: usize, span_hz: u64) -> Vec<WidebandGroup> {
    let limit = max_channels.max(1);
    let usable = tile_width_hz(span_hz as f64);
    let mut indexed: Vec<(usize, ScanItem)> = plan
        .iter()
        .enumerate()
        .map(|(idx, item)| (idx, item.clone()))
        .collect();
    indexed.sort_by(|a, b| a.1 .0.cmp(&b.1 .0).then(a.0.cmp(&b.0)));
    let mut groups: Vec<WidebandGroup> = Vec::new();
    let mut tile_items: Vec<(usize, ScanItem)> = Vec::new();
    let mut tile_start: u64 = 0;

    fn flush(
        tile_items: &mut Vec<(usize, ScanItem)>,
        groups: &mut Vec<WidebandGroup>,
        limit: usize,
    ) {
        if tile_items.is_empty() {
            return;
        }
        let freqs: Vec<u64> = tile_items.iter().map(|(_, item)| item.0).collect();
        let fmin = *freqs.iter().min().unwrap_or(&0);
        let fmax = *freqs.iter().max().unwrap_or(&0);
        let center = ((fmin as f64 + fmax as f64) / 2.0).round_ties_even() as u64;
        let mut ordered = std::mem::take(tile_items);
        ordered.sort_by_key(|(idx, _)| *idx);
        for chunk in ordered.chunks(limit.max(1)) {
            let batch: Vec<ScanItem> = chunk.iter().map(|(_, item)| item.clone()).collect();
            groups.push(WidebandGroup {
                center_hz: center,
                items: batch,
            });
        }
    }

    for (idx, item) in indexed {
        let freq = item.0;
        let mode = if item.1.is_empty() {
            "nfm".to_string()
        } else {
            item.1.clone()
        };
        if is_digital(&mode) || limit <= 1 {
            flush(&mut tile_items, &mut groups, limit);
            groups.push(WidebandGroup {
                center_hz: freq,
                items: vec![item],
            });
            continue;
        }
        if !tile_items.is_empty() && (freq as f64 - tile_start as f64) > usable {
            flush(&mut tile_items, &mut groups, limit);
        }
        if tile_items.is_empty() {
            tile_start = freq;
        }
        tile_items.push((idx, item));
    }
    flush(&mut tile_items, &mut groups, limit);
    groups
}

/// Backward-compatible list-of-items view of [`tile_groups`].
pub fn group_plan(
    plan: &[ScanItem],
    max_channels: usize,
    span_hz: u64,
) -> Vec<Vec<ScanItem>> {
    tile_groups(plan, max_channels, span_hz)
        .into_iter()
        .map(|group| group.items)
        .collect()
}

/// Enable/disable raw-IQ/spectrum-only mode on the scanning receiver.
pub fn set_spectrum_only(engine: &Engine, active: bool, transport: &Arc<dyn SdrDevice>) {
    if transport.set_scan_spectrum_only(active) {
        return;
    }
    if engine.device.is_multi() {
        engine.device.set_scan_spectrum_only(active);
    } else {
        engine
            .device
            .set_compute_mode(if active { "spectrum" } else { "full" });
    }
}

/// Whether a time-limited tile visit is over.
///
/// Only CONFIRMED recordings extend a visit (`busy_extra_s` covers the
/// longest allowed recording). Pending candidates never hold the tile: when
/// the visit time is up and only candidates remain, the tile is abandoned so
/// the sweep moves on to the next tile/band.
pub fn visit_expired(
    elapsed_s: f64,
    visit_s: f64,
    busy_extra_s: f64,
    recording_active: bool,
) -> bool {
    elapsed_s >= visit_s
        && (!recording_active || elapsed_s >= visit_s + busy_extra_s.max(0.0))
}

/// Whether a new candidate started at *elapsed_s* in a time-limited tile can
/// still be confirmed and recorded for its full `max_record_s` limit before the
/// visit's absolute deadline (`visit_s + busy_extra_s`).  Starting late leaves
/// only a few seconds before the tile aborts the channel, which produced short
/// 3–14 s clips of a station that should have recorded for the full 30 s limit.
pub fn recording_fits_visit(
    elapsed_s: f64,
    visit_s: f64,
    busy_extra_s: f64,
    hold_s: f64,
    max_record_s: f64,
) -> bool {
    let remaining = visit_s + busy_extra_s.max(0.0) - elapsed_s;
    remaining + 1e-9 >= hold_s.max(0.0) + max_record_s.max(0.0) + 0.5
}

/// Extra time a multi-tile visit may stay while a confirmed recording runs.
pub fn tile_busy_extra_for(max_record_seconds: u64, default_max_record: u64) -> f64 {
    let max_record = if max_record_seconds > 0 {
        max_record_seconds
    } else if default_max_record > 0 {
        default_max_record
    } else {
        300
    };
    TILE_BUSY_EXTRA_S.max(max_record as f64 + TILE_BUSY_MARGIN_S)
}

pub fn tile_busy_extra_s(engine: &Engine) -> f64 {
    let max_record = engine.profile().max_record_seconds;
    tile_busy_extra_for(max_record, config::global().max_record_seconds)
}

/// Effective recording length limit in seconds (profile override, then global
/// `max_record_seconds`, then 300 s — same rule as `tile_busy_extra_for`).
pub fn effective_max_record_s(engine: &Engine) -> f64 {
    let profile_max = engine.profile().max_record_seconds;
    let global_max = config::global().max_record_seconds;
    let value = if profile_max > 0 {
        profile_max
    } else if global_max > 0 {
        global_max
    } else {
        300
    };
    value as f64
}

/// How long an unconfirmed candidate may wait for its first verdict.
pub fn candidate_hold_s(rf: Option<&RecordFilter>) -> f64 {
    let Some(rf) = rf else {
        return CANDIDATE_CONFIRM_S;
    };
    let wait_s = if rf.weak_enabled {
        rf.weak_wait_ms / 1000.0
    } else {
        0.0
    };
    let voice_wait_s = if rf.voice_enabled {
        rf.voice_window_ms / 1000.0 + 0.5
    } else {
        0.0
    };
    CANDIDATE_CONFIRM_S
        .max(wait_s)
        .max(voice_wait_s)
        .max(CANDIDATE_EVIDENCE_S + 0.15)
}

enum ReadOutcome {
    Iq(AudioChunk, Arc<Vec<Complex32>>),
    Skip,
    Interrupted,
}

async fn read_iq_block(
    engine: &Arc<Engine>,
    transport: &Arc<dyn SdrDevice>,
    direct_read: bool,
) -> Result<ReadOutcome, String> {
    let chunk = if direct_read {
        engine.read_chunk().await?
    } else {
        transport.read().await?
    };
    let iq = if let Some(raw) = chunk.raw_iq.clone() {
        raw
    } else {
        match chunk.iq_cu8.as_deref() {
            Some(raw) if !raw.is_empty() => Arc::new(parse_cu8_iq(raw)),
            Some(_) => return Ok(ReadOutcome::Interrupted),
            None => return Ok(ReadOutcome::Skip),
        }
    };
    if iq.is_empty() {
        return Ok(ReadOutcome::Skip);
    }
    Ok(ReadOutcome::Iq(chunk, iq))
}

async fn demod_channels(
    channels: &[WidebandChannel],
    targets: &[usize],
    iq: &Arc<Vec<Complex32>>,
) -> Result<Vec<AudioChunk>, String> {
    if targets.is_empty() {
        return Ok(Vec::new());
    }
    let mut handles = Vec::with_capacity(targets.len());
    for &idx in targets {
        let dsp = channels[idx].dsp.clone();
        let iq = iq.clone();
        handles.push(tokio::task::spawn_blocking(move || {
            let _t = crate::prof::Timer::start(crate::prof::WB_DEMOD);
            let mut guard = dsp.lock().unwrap_or_else(|e| e.into_inner());
            guard.demod_iq(iq.as_slice(), false, false)
        }));
    }
    let mut results = Vec::with_capacity(handles.len());
    for handle in handles {
        results.push(
            handle
                .await
                .map_err(|e| format!("wideband DSP worker failed: {e}"))?,
        );
    }
    Ok(results)
}

async fn feed_active_channels(
    channels: &mut [WidebandChannel],
    targets: &[usize],
    chunk: &AudioChunk,
    iq: &Arc<Vec<Complex32>>,
    now: Instant,
) -> Result<(), String> {
    if targets.is_empty() {
        return Ok(());
    }
    let results = demod_channels(channels, targets, iq).await?;
    for (&idx, result) in targets.iter().zip(results.iter()) {
        channels[idx].process(chunk, result, now).await?;
    }
    Ok(())
}

/// Snapshot view of the channels that are currently verifying a candidate
/// or recording (idle/finished channels are not active and are omitted).
/// Candidates are hidden until they have demodulated at least one IQ block
/// (`blocks_seen > 0`); recordings are always listed.
fn active_channel_infos(channels: &[WidebandChannel], band_search: bool) -> Vec<ActiveChannelInfo> {
    let mut list: Vec<ActiveChannelInfo> = channels
        .iter()
        .filter(|ch| {
            ch.state == "recording" || (ch.state == "candidate" && ch.blocks_seen > 0)
        })
        .map(|ch| ActiveChannelInfo {
            freq: ch.freq,
            mode: ch.mode.clone(),
            name: ch.name.clone(),
            state: ch.state.to_string(),
            snr: if ch.snr.is_finite() {
                Some(round1(ch.snr))
            } else {
                None
            },
            spectral_snr: ch
                .spectral_snr
                .filter(|v| v.is_finite())
                .map(round1),
            band_search,
            kind: if band_search { "peak".into() } else { "profile".into() },
            gate_kind: ch.last_gate_kind.to_string(),
            signal_ms: (ch.candidate_signal_s.max(0.0) * 1000.0).round() as u64,
            eval_ms: (ch.candidate_eval_s.max(0.0) * 1000.0).round() as u64,
            share_pct: if ch.candidate_eval_s > 0.0 {
                Some(round1(
                    100.0 * ch.candidate_signal_s / ch.candidate_eval_s,
                ))
            } else {
                None
            },
            reject_reason: ch.reject_reason.map(|r| r.to_string()),
        })
        .collect();
    list.sort_by_key(|c| (c.freq, c.state != "recording"));
    list
}

/// Abort every candidate (never recordings) whose spectral selection SNR is
/// below the current profile squelch. Candidates are removed from `active`
/// immediately so they disappear from `active_channels` on the same tick.
/// Returns true when at least one candidate was dropped.
async fn drop_candidates_below_squelch(
    active: &mut Vec<WidebandChannel>,
    squelch_db: f64,
) -> bool {
    let mut dropped = false;
    for channel in active.iter_mut() {
        if channel.state == "candidate"
            && channel
                .spectral_snr
                .map(|spectral| spectral.is_finite() && squelch_db > spectral)
                .unwrap_or(false)
        {
            channel.abort().await;
            channel.visit_done = true;
            dropped = true;
        }
    }
    if dropped {
        active.retain(|ch| ch.state != "idle");
    }
    dropped
}

/// Abort every pending candidate (never recordings) and drop it from
/// `active`. A candidate has not emitted `signal_start` yet, so aborting it
/// only discards the temporary clip (no `signal_end`/`signal_discard`).
async fn abort_pending_candidates(active: &mut Vec<WidebandChannel>) {
    for channel in active.iter_mut() {
        if channel.state == "candidate" {
            channel.abort().await;
            channel.visit_done = true;
        }
    }
    active.retain(|ch| ch.state != "idle");
}

/// One virtual VFO with independent demod state and recording state.
pub struct WidebandChannel {
    engine: Arc<Engine>,
    pub freq: u64,
    pub mode: String,
    pub name: Option<String>,
    pub state: &'static str,
    visit_done: bool,
    created_at: Instant,
    noise_floor: Option<f64>,
    peak: f64,
    snr: f64,
    /// Spectral selection SNR that picked this channel (None when it was
    /// created without a spectral prefilter, e.g. non-peak batches).
    pub spectral_snr: Option<f64>,
    /// Number of demodulated IQ blocks fed through `process()`.
    pub blocks_seen: u64,
    last_signal_at: Option<Instant>,
    last_active: Instant,
    started_candidate_at: Instant,
    candidate_total: u32,
    candidate_eval: u32,
    candidate_signal: u32,
    candidate_noise: u32,
    candidate_eval_s: f64,
    candidate_signal_s: f64,
    candidate_tone_s: f64,
    initial_tone: bool,
    /// Last voice/noise-gate verdict for this channel.
    last_gate_kind: &'static str,
    /// Reason the last candidate was rejected (diagnostics).
    reject_reason: Option<&'static str>,
    candidate_snr_sum: f64,
    candidate_snr_blocks: u32,
    /// Leading-silence trimming (toggle: record_filter.trim_lead).
    trim_lead_bytes: u64,
    written_bytes: u64,
    first_signal_offset: Option<u64>,
    gate: AudioWindow,
    recent: VecDeque<bool>,
    wav: Option<WavWriter>,
    path: Option<PathBuf>,
    info: Option<RecordingInfo>,
    rec_id: String,
    dsp: Arc<StdMutex<Dsp>>,
    /// Engine mode bandwidth at channel creation (for noise-density scaling).
    ref_bw: u32,
}

impl WidebandChannel {
    #[allow(clippy::too_many_arguments)]
    pub async fn new(
        engine: Arc<Engine>,
        freq: u64,
        mode: String,
        name: Option<String>,
        center: u64,
        sample_rate: u32,
        iq_scale: f64,
    ) -> Self {
        let mode = if mode.is_empty() { "nfm".to_string() } else { mode };
        let bandwidth = engine.mode_bandwidth_hz(&mode).await;
        let (filter_window, filter_order, _filter_audio) =
            engine.channel_filter_settings().await;
        let current_mode = engine.current_mode_name().await;
        let ref_bw = engine.mode_bandwidth_hz(&current_mode).await.max(1);
        let mut dsp = Dsp::new(sample_rate);
        dsp.mode = mode.clone();
        dsp.compute_mode = "full".into();
        dsp.input_iq_scale = if iq_scale.is_finite() && iq_scale != 0.0 {
            iq_scale
        } else {
            1.0
        };
        dsp.bandwidth = Some(bandwidth);
        dsp.filter_window = filter_window;
        dsp.filter_order = filter_order;
        // The voice/noise gate must always analyse band-limited audio, even
        // when the live audio filter toggle is off; unfiltered wideband hiss
        // makes every weak signal look like noise.
        dsp.filter_audio = true;
        dsp.offset_hz = freq as i64 - center as i64;
        let now = Instant::now();
        Self {
            engine,
            freq,
            mode,
            name,
            state: "idle",
            visit_done: false,
            created_at: now,
            noise_floor: None,
            peak: -120.0,
            snr: 0.0,
            spectral_snr: None,
            blocks_seen: 0,
            last_signal_at: None,
            last_active: now,
            started_candidate_at: now,
            candidate_total: 0,
            candidate_eval: 0,
            candidate_signal: 0,
            candidate_noise: 0,
            candidate_eval_s: 0.0,
            candidate_signal_s: 0.0,
            candidate_tone_s: 0.0,
            initial_tone: false,
            last_gate_kind: "",
            reject_reason: None,
            candidate_snr_sum: 0.0,
            candidate_snr_blocks: 0,
            trim_lead_bytes: 0,
            written_bytes: 0,
            first_signal_offset: None,
            gate: AudioWindow::new(AUDIO_SR),
            recent: VecDeque::with_capacity(16),
            wav: None,
            path: None,
            info: None,
            rec_id: String::new(),
            dsp: Arc::new(StdMutex::new(dsp)),
            ref_bw,
        }
    }

    fn push_recent(&mut self, value: bool) {
        if self.recent.len() >= 16 {
            self.recent.pop_front();
        }
        self.recent.push_back(value);
    }

    fn update_floor(&mut self, main_chunk: &AudioChunk, result: &AudioChunk) {
        let mut target: Option<f64> = None;
        if let Some(noise_db) = main_chunk.noise_db.filter(|n| n.is_finite()) {
            let chan_bw = self
                .dsp
                .lock()
                .unwrap_or_else(|e| e.into_inner())
                .effective_bandwidth() as f64;
            let ref_bw = self.ref_bw as f64;
            target = Some(
                noise_db
                    + 10.0 * (chan_bw.max(1.0) / ref_bw.max(1.0)).log10(),
            );
        }
        if let Some(target) = target {
            let target = target.clamp(-130.0, -20.0);
            self.noise_floor = Some(match self.noise_floor {
                Some(old) => (old * 0.88 + target * 0.12).clamp(-130.0, -20.0),
                None => target,
            });
            return;
        }
        let rssi = result.rssi;
        self.noise_floor = Some(match self.noise_floor {
            None => rssi.clamp(-130.0, -20.0),
            Some(mut floor) => {
                if rssi < floor {
                    floor = floor * 0.5 + rssi * 0.5;
                } else if rssi - floor <= 3.0 {
                    floor += 0.02;
                }
                floor.clamp(-130.0, -20.0)
            }
        });
    }

    fn reset_trim_state(&mut self) {
        self.trim_lead_bytes = 0;
        self.written_bytes = 0;
        self.first_signal_offset = None;
    }

    fn close_candidate(&mut self, delete: bool) {
        let wav = self.wav.take();
        let path = self.path.take();
        self.info = None;
        self.rec_id.clear();
        self.reset_trim_state();
        self.peak = -120.0;
        self.snr = 0.0;
        self.recent.clear();
        if let Some(mut wav) = wav {
            wav.close();
        }
        if delete {
            if let Some(path) = path {
                let _ = std::fs::remove_file(path);
            }
        }
    }

    async fn finish_recording(&mut self) {
        let wav = self.wav.take();
        let info = self.info.take();
        let path = self.path.take();
        let rec_id = std::mem::take(&mut self.rec_id);
        self.state = "idle";
        self.peak = -120.0;
        self.snr = 0.0;
        self.recent.clear();
        let (Some(mut wav), Some(mut info), Some(path)) = (wav, info, path) else {
            return;
        };
        let mut size = wav.close();
        let skip = self.trim_lead_bytes;
        self.reset_trim_state();
        if skip > 0 && size > skip {
            let skip_even = skip & !1u64;
            if skip_even > 0 {
                if let Ok(raw) = std::fs::read(&path) {
                    let start = 44usize + skip_even as usize;
                    if raw.len() >= start + 2 {
                        let mut data = &raw[start..];
                        let even_len = data.len() & !1usize;
                        data = &data[..even_len];
                        let mut out = Vec::with_capacity(44 + even_len);
                        out.extend_from_slice(&wav_header(AUDIO_SR, 1, 16, even_len as u32));
                        out.extend_from_slice(data);
                        if std::fs::write(&path, &out).is_ok() {
                            size = even_len as u64;
                        }
                    }
                }
            }
        }
        info.ended_at = Some(Utc::now());
        info.duration_ms = (size / 2 * 1000 / AUDIO_SR as u64) as i64;
        info.size_bytes = size + 44;
        let profile = self.engine.profile();
        if info.duration_ms < profile.min_signal_ms as i64 {
            eprintln!(
                "[wideband] {:.4} MHz {}: discarded short recording ({} ms)",
                self.freq as f64 / 1e6,
                self.mode,
                info.duration_ms
            );
            let _ = std::fs::remove_file(&path);
            self.engine.hub.publish_json(&json!({
                "type": "signal_discard",
                "rec_id": rec_id,
            }));
        } else {
            eprintln!(
                "[wideband] {:.4} MHz {}: saved {} ms (snr {:.1} dB)",
                self.freq as f64 / 1e6,
                self.mode,
                info.duration_ms,
                info.peak_snr.unwrap_or(0.0)
            );
            self.engine.storage.add(&info);
            self.engine.hub.publish_json(&json!({
                "type": "signal_end",
                "recording": info.public_value(),
            }));
        }
    }

    pub async fn abort(&mut self) {
        if self.state == "candidate" {
            self.close_candidate(true);
            self.state = "idle";
        } else if self.state == "recording" {
            self.finish_recording().await;
        }
    }

    pub async fn process(
        &mut self,
        main_chunk: &AudioChunk,
        result: &AudioChunk,
        now: Instant,
    ) -> Result<(), String> {
        let pcm = result.pcm.clone();
        if pcm.is_empty() || self.visit_done {
            return Ok(());
        }
        self.blocks_seen = self.blocks_seen.saturating_add(1);
        if self.engine.is_ignored(self.freq) {
            if self.state != "idle" {
                self.abort().await;
            }
            return Ok(());
        }
        self.update_floor(main_chunk, result);
        let floor = self.noise_floor.unwrap_or(result.rssi);
        let snr = (result.rssi - floor).max(0.0);
        self.snr = snr;
        if result.rssi > self.peak {
            self.peak = result.rssi;
        }
        let noise_gate = config::global().noise_gate();
        let mut kind: &'static str = "voice";
        if noise_gate {
            // SNR/mode-aware relaxation for weak narrow-band voice.
            let base_filter = config::global().record_filter();
            let eff = analysis::effective_record_filter(&base_filter, &self.mode, snr);
            self.gate.set_override(Some(eff));
            kind = self.gate.push(&pcm);
        }
        self.last_gate_kind = kind;
        let signal_kind = analysis::is_signal(kind);
        let profile = self.engine.profile();
        // Live threshold re-check: a raised squelch immediately drops a
        // candidate whose spectral selection SNR no longer clears it.
        // Recordings that already started finish normally.
        if self.state == "candidate"
            && self
                .spectral_snr
                .map(|spectral| spectral.is_finite() && profile.squelch_db > spectral)
                .unwrap_or(false)
        {
            self.close_candidate(true);
            self.state = "idle";
            self.visit_done = true;
            return Ok(());
        }
        let signal_ok = snr >= profile.squelch_db && (!noise_gate || signal_kind);
        let hold_threshold = (profile.squelch_db - RECORD_HOLD_HYSTERESIS_DB).max(0.0);
        let record_ok = snr >= hold_threshold;
        let rf = if noise_gate {
            Some(config::global().record_filter())
        } else {
            None
        };

        match self.state {
            "idle" => {
                if snr < profile.squelch_db {
                    return Ok(());
                }
                let rec_id = new_id();
                let started = Utc::now();
                let path = path_for(&started, &rec_id, self.freq, self.name.as_deref());
                let mut wav = WavWriter::create(&path, AUDIO_SR, 1)
                    .map_err(|e| format!("cannot create wideband recording file: {e}"))?;
                let info = RecordingInfo {
                    id: rec_id.clone(),
                    sdr: self.engine.device.info().id,
                    freq: self.freq,
                    mode: self.mode.clone(),
                    name: self.name.clone(),
                    started_at: started,
                    ended_at: None,
                    duration_ms: 0,
                    peak_snr: Some(round1((self.peak - floor).max(0.0))),
                    rssi: Some(round1(self.peak)),
                    codec: AUDIO_CODEC.into(),
                    sample_rate: AUDIO_SR,
                    channels: 1,
                    size_bytes: 0,
                    path: path.to_string_lossy().to_string(),
                    wideband: true,
                };
                self.reset_trim_state();
                if signal_ok {
                    self.first_signal_offset = Some(0);
                }
                wav.write(&pcm);
                self.written_bytes = pcm.len() as u64;
                self.wav = Some(wav);
                self.path = Some(path);
                self.info = Some(info);
                self.rec_id = rec_id;
                self.state = "candidate";
                self.reject_reason = None;
                self.candidate_snr_sum = snr;
                self.candidate_snr_blocks = 1;
                self.started_candidate_at = now;
                self.candidate_total = 1;
                let block_s = pcm.len() as f64 / 2.0 / AUDIO_SR as f64;
                let gate_counted = !noise_gate || self.gate.ready;
                self.candidate_eval = if gate_counted { 1 } else { 0 };
                self.candidate_signal = if signal_ok { 1 } else { 0 };
                self.candidate_eval_s = if gate_counted { block_s } else { 0.0 };
                self.candidate_signal_s = if gate_counted && signal_ok { block_s } else { 0.0 };
                self.candidate_tone_s = if gate_counted && kind == "tone" { block_s } else { 0.0 };
                self.candidate_noise = if kind == "noise" { 1 } else { 0 };
                self.initial_tone = kind == "tone";
                self.last_signal_at = if signal_ok { Some(now) } else { None };
                self.recent.clear();
                self.recent.push_back(signal_ok);
                Ok(())
            }
            "candidate" => {
                if self.wav.is_none() || self.info.is_none() {
                    self.state = "idle";
                    return Ok(());
                }
                if signal_ok && self.first_signal_offset.is_none() {
                    self.first_signal_offset = Some(self.written_bytes);
                }
                if let Some(wav) = self.wav.as_mut() {
                    wav.write(&pcm);
                }
                self.written_bytes = self.written_bytes.saturating_add(pcm.len() as u64);
                self.candidate_total += 1;
                let block_s = pcm.len() as f64 / 2.0 / AUDIO_SR as f64;
                if !noise_gate || self.gate.ready {
                    self.candidate_eval += 1;
                    self.candidate_eval_s += block_s;
                    if signal_ok {
                        self.candidate_signal_s += block_s;
                    }
                    if kind == "tone" {
                        self.candidate_tone_s += block_s;
                    }
                    self.push_recent(signal_ok);
                }
                if signal_ok {
                    self.candidate_signal += 1;
                    self.last_signal_at = Some(now);
                }
                if kind == "noise" {
                    self.candidate_noise += 1;
                }
                self.candidate_snr_sum += snr;
                self.candidate_snr_blocks = self.candidate_snr_blocks.saturating_add(1);
                let avg_snr = if self.candidate_snr_blocks > 0 {
                    self.candidate_snr_sum / self.candidate_snr_blocks as f64
                } else {
                    0.0
                };
                let elapsed = now
                    .saturating_duration_since(self.started_candidate_at)
                    .as_secs_f64();
                if elapsed < CANDIDATE_CONFIRM_S {
                    return Ok(());
                }
                let mut accept = true;
                let mut reject_reason: &'static str = "rejected";
                // Absolute 2.5 dB floor: noise peaks admitted by a very low
                // squelch average ~1 dB channel SNR; real 8 dB stations stay
                // safely above this.
                let min_cand_snr = (profile.squelch_db * 0.65).max(2.5);
                if self.candidate_eval_s >= 0.30
                    && self.candidate_snr_blocks >= 3
                    && avg_snr < min_cand_snr
                {
                    accept = false;
                    reject_reason = "low_snr";
                } else if let Some(rf) = rf.as_ref() {
                    // Confirm as soon as enough gate-evaluated audio accumulated
                    // and the signal share over the candidate window reaches
                    // confirm_percent.  If the first 0.6 s are a silent WAV
                    // intro, keep observing up to the voice/weak hold window
                    // (>= 0.6 s, ~1.3-1.8 s of *audio*, not wall time) before a
                    // negative verdict; slow sources need much more wall time.
                    let pct = rf.confirm_percent as f64;
                    let evidence_ok = self.candidate_eval_s >= CANDIDATE_EVIDENCE_S
                        || self.candidate_tone_s >= CANDIDATE_TONE_EVIDENCE_S;
                    let share_ok = evidence_ok
                        && self.candidate_signal_s > 0.0
                        && self.candidate_signal_s * 100.0
                            >= self.candidate_eval_s * pct;
                    accept = share_ok;
                    let wait_s = if rf.weak_enabled {
                        rf.weak_wait_ms / 1000.0
                    } else {
                        0.0
                    };
                    let voice_wait_s = if rf.voice_enabled {
                        rf.voice_window_ms / 1000.0 + 0.5
                    } else {
                        0.0
                    };
                    let hold_s = CANDIDATE_CONFIRM_S
                        .max(wait_s)
                        .max(voice_wait_s)
                        .max(CANDIDATE_EVIDENCE_S + 0.15);
                    let window_s = hold_s.max(CANDIDATE_EVIDENCE_S);
                    let hard_wall_s = (window_s * 25.0).max(10.0);
                    if !accept {
                        if self.candidate_eval_s < window_s && elapsed < hard_wall_s {
                            return Ok(());
                        }
                        reject_reason = if elapsed >= hard_wall_s
                            && self.candidate_eval_s < window_s
                        {
                            "timeout"
                        } else if self.candidate_signal_s <= 0.0 {
                            "no_voice_share"
                        } else {
                            "low_voice_share"
                        };
                    }
                }
                if !accept {
                    self.reject_reason = Some(reject_reason);
                    let share = if self.candidate_eval_s > 0.0 {
                        100.0 * self.candidate_signal_s / self.candidate_eval_s
                    } else {
                        0.0
                    };
                    eprintln!(
                        "[wideband] {:.4} MHz {}: rejected ({}, snr {:.1} dB avg {:.1} dB, kind={}, voice {:.2}/{:.2}s = {:.0}%, {}/{} blocks)",
                        self.freq as f64 / 1e6,
                        self.mode,
                        reject_reason,
                        self.snr,
                        avg_snr,
                        self.last_gate_kind,
                        self.candidate_signal_s,
                        self.candidate_eval_s,
                        share,
                        self.candidate_signal,
                        self.candidate_total,
                    );
                    self.close_candidate(true);
                    self.state = "idle";
                    self.visit_done = true;
                    return Ok(());
                }
                let public = if let Some(info) = self.info.as_mut() {
                    info.peak_snr = Some(round1((self.peak - floor).max(0.0)));
                    info.rssi = Some(round1(self.peak));
                    info.public_value()
                } else {
                    Value::Null
                };
                self.state = "recording";
                self.reject_reason = None;
                let trim_enabled = rf
                    .as_ref()
                    .map(|r| r.trim_lead)
                    .unwrap_or_else(|| config::global().record_filter().trim_lead);
                self.trim_lead_bytes = if trim_enabled {
                    self.first_signal_offset.unwrap_or(0)
                } else {
                    0
                };
                self.last_active = if record_ok {
                    now
                } else {
                    self.started_candidate_at
                };
                self.recent.clear();
                self.recent.push_back(record_ok);
                eprintln!(
                    "[wideband] {:.4} MHz {}: signal_start ({}, snr {:.1} dB, gate {:.0}%, voice {:.2}/{:.2}s)",
                    self.freq as f64 / 1e6,
                    self.mode,
                    kind,
                    self.snr,
                    if self.candidate_eval_s > 0.0 { 100.0 * self.candidate_signal_s / self.candidate_eval_s } else { 0.0 },
                    self.candidate_signal_s,
                    self.candidate_eval_s,
                );
                self.engine.hub.publish_json(&json!({
                    "type": "signal_start",
                    "recording": public,
                }));
                Ok(())
            }
            "recording" => {
                if self.wav.is_none() || self.info.is_none() {
                    self.state = "idle";
                    return Ok(());
                }
                if let Some(wav) = self.wav.as_mut() {
                    wav.write(&pcm);
                }
                // Keep recording on energy/SNR, not on the start classifier:
                // a continuous station must stay one file even when several
                // seconds of its audio are classified as noise-like.
                self.push_recent(record_ok);
                let pct = rf.as_ref().map(|f| f.confirm_percent).unwrap_or(33);
                let needed = ((self.recent.len() as i64 * pct) / 100).max(1);
                let ones = self.recent.iter().filter(|b| **b).count() as i64;
                if record_ok && ones >= needed {
                    self.last_active = now;
                }
                let max_record = if profile.max_record_seconds > 0 {
                    profile.max_record_seconds
                } else {
                    config::global().max_record_seconds
                };
                let max_bytes = max_record
                    .saturating_mul(AUDIO_SR as u64)
                    .saturating_mul(2);
                let wav_bytes = self.wav.as_ref().map(|w| w.data_bytes as u64).unwrap_or(0);
                if (now.saturating_duration_since(self.last_active).as_millis() as u64)
                    >= profile.hang_ms
                {
                    self.finish_recording().await;
                    self.visit_done = true;
                } else if wav_bytes >= max_bytes {
                    self.finish_recording().await;
                    self.visit_done = true;
                }
                Ok(())
            }
            _ => Ok(()),
        }
    }
}

/// Decode one displayed panorama byte back to relative dB above the 0-dB
/// noise baseline. Inverse of the tuner encoding
/// `byte = ((rel_db - SPECTRUM_LO_DB) / (SPECTRUM_HI_DB - SPECTRUM_LO_DB)) * 255`
/// used for the `spectrum` event the waterfall/spectrum plot draws.
pub fn spectrum_byte_to_db(byte: u8) -> f64 {
    SPECTRUM_LO_DB + (byte as f64) * (SPECTRUM_HI_DB - SPECTRUM_LO_DB) / 255.0
}

/// Half-width (in display bins) of the window whose tallest visible bin
/// represents a channel of bandwidth `bw_hz` on a panorama of `bins` bins
/// over `span_hz`. At least one bin on each side so a narrow signal that
/// falls between two display bins (or is smeared by the window main lobe) is
/// still measured at the height actually plotted.
pub fn display_channel_half_bins(bw_hz: f64, span_hz: f64, bins: usize) -> usize {
    if bins == 0 || !(span_hz > 0.0) {
        return 0;
    }
    let bw = if bw_hz.is_finite() && bw_hz > 0.0 {
        bw_hz
    } else {
        0.0
    };
    let bw_bins = bw / span_hz * bins as f64;
    ((bw_bins / 2.0).round() as usize).max(1)
}

/// Nearest display bin index for an absolute frequency (bin `bins/2` is the
/// LO center, matching the fftshift'ed PSD the tuners encode).
pub fn display_bin_for_hz(
    center_hz: u64,
    span_hz: f64,
    bins: usize,
    freq_hz: f64,
) -> Option<i64> {
    if bins == 0 || !(span_hz > 0.0) || !freq_hz.is_finite() {
        return None;
    }
    let offset = freq_hz - center_hz as f64;
    if offset <= -span_hz / 2.0 || offset >= span_hz / 2.0 {
        return None;
    }
    let idx = (offset / span_hz * bins as f64).round_ties_even() as i64
        + (bins / 2) as i64;
    if idx < 0 || idx >= bins as i64 {
        return None;
    }
    Some(idx)
}

/// Visible peak inside the channel window: `(height_db, nearest_bin_index,
/// peak_centre_bin)`. The peak centre is the midpoint of the contiguous run of
/// tallest bins around the window maximum, so a saturated/wide peak maps to
/// its centre instead of one of its edges.
fn displayed_channel_peak_info(
    spectrum: &[u8],
    center_hz: u64,
    span_hz: f64,
    freq_hz: f64,
    bw_hz: f64,
) -> Option<(f64, usize, f64)> {
    let n = spectrum.len();
    let idx = display_bin_for_hz(center_hz, span_hz, n, freq_hz)?;
    let half = display_channel_half_bins(bw_hz, span_hz, n) as i64;
    let lo = (idx - half).max(0) as usize;
    let hi = (idx + half).min(n as i64 - 1) as usize;
    if lo > hi {
        return None;
    }
    let mut best_val = spectrum[lo];
    let mut first = lo;
    let mut last = lo;
    for i in lo..=hi {
        let value = spectrum[i];
        if value > best_val {
            best_val = value;
            first = i;
            last = i;
        } else if value == best_val && i > last {
            last = i;
        }
    }
    // Extend over the whole taller-or-equal plateau across the spectrum so
    // the centre is independent of which part of the plateau the window saw.
    let mut run_lo = first;
    while run_lo > 0 && spectrum[run_lo - 1] == best_val {
        run_lo -= 1;
    }
    let mut run_hi = last;
    while run_hi + 1 < n && spectrum[run_hi + 1] == best_val {
        run_hi += 1;
    }
    let centre_bin = (run_lo as f64 + run_hi as f64) / 2.0;
    Some((spectrum_byte_to_db(best_val), idx as usize, centre_bin))
}

/// Visible peak height (relative dB above the 0-dB noise baseline) of the
/// displayed panorama in the bins covering `freq_hz ± bw_hz/2` (at least one
/// bin either side). Returns `(height_db, nearest_bin_index)`.
pub fn displayed_channel_peak_db(
    spectrum: &[u8],
    center_hz: u64,
    span_hz: f64,
    freq_hz: u64,
    bw_hz: f64,
) -> Option<(f64, usize)> {
    let (height, idx, _centre) = displayed_channel_peak_info(
        spectrum,
        center_hz,
        span_hz,
        freq_hz as f64,
        bw_hz,
    )?;
    Some((height, idx))
}

/// Spectral prefilter for profile channels, measured on the DISPLAYED
/// panorama (`spectrum` = the exact `chunk.spectrum` bytes sent to the
/// waterfall/spectrum plot).
///
/// For every item the score is the tallest visible bin in the channel window
/// (relative dB above the 0-dB noise baseline), i.e. exactly what the user
/// sees as the peak height at that frequency. Items whose visible peak does
/// not reach `threshold_db` (`profile.squelch_db`, the threshold line) are
/// omitted, so a channel is only selected when the plotted peak reaches the
/// squelch line and the returned SNR equals the plotted peak height.
///
/// With `wideband_nearest_peak` enabled, profile frequencies that all see the
/// same visible peak plateau are reduced to the one **closest to the peak
/// centre** (instead of the legacy lowest-frequency point at the plateau edge).
pub fn spectrum_channel_scores(
    spectrum: &[u8],
    center_hz: u64,
    span_hz: f64,
    items: &[(u64, String, Option<String>, f64)],
    threshold_db: f64,
) -> Vec<(f64, ScanItem)> {
    let n = spectrum.len();
    if n < 8 || !(span_hz > 0.0) || items.is_empty() {
        return Vec::new();
    }
    if crate::config::global().wideband_nearest_peak() {
        // Cluster profile points by the visible peak they see instead of by
        // the exact quantized peak bin: shifted channel windows can report
        // neighbouring centre bins of the same wide WFM hump, which used to
        // create duplicate candidates (e.g. 90.3 and 90.5 for a 90.4 station).
        let mut clusters: Vec<(f64, f64, f64, ScanItem)> = Vec::new();
        for (freq, mode, name, bw_hz) in items {
            let Some((height, _idx, centre_bin)) = displayed_channel_peak_info(
                spectrum,
                center_hz,
                span_hz,
                *freq as f64,
                *bw_hz,
            ) else {
                continue;
            };
            if !height.is_finite() || height < threshold_db {
                continue;
            }
            let peak_hz = center_hz as f64
                + (centre_bin - (n / 2) as f64) * span_hz / n as f64;
            let dist = (*freq as f64 - peak_hz).abs();
            let item = (*freq, mode.clone(), name.clone());
            let tol = channel_guard_hz(*bw_hz);
            if let Some(entry) = clusters
                .iter_mut()
                .find(|entry| (entry.0 - peak_hz).abs() <= tol)
            {
                let better = dist < entry.1 - 1e-9
                    || ((dist - entry.1).abs() <= 1e-9 && item.0 < entry.3 .0);
                if better {
                    entry.1 = dist;
                    entry.2 = height;
                    entry.3 = item;
                }
            } else {
                clusters.push((peak_hz, dist, height, item));
            }
        }
        let mut scored: Vec<(f64, ScanItem)> = clusters
            .into_iter()
            .map(|(_peak, _dist, height, item)| (height, item))
            .collect();
        scored.sort_by_key(|(_, item)| item.0);
        return scored;
    }
    let mut scored: Vec<(f64, ScanItem)> = Vec::new();
    for (freq, mode, name, bw_hz) in items {
        let Some((height, _)) =
            displayed_channel_peak_db(spectrum, center_hz, span_hz, *freq, *bw_hz)
        else {
            continue;
        };
        if height.is_finite() && height >= threshold_db {
            scored.push((height, (*freq, mode.clone(), name.clone())));
        }
    }
    scored.sort_by_key(|(_, item)| item.0);
    scored
}

/// Local SNR maxima above threshold, strongest first (one per cluster).
pub fn rank_peak_candidates(
    scored: &[(f64, ScanItem)],
    bw_by_mode: &HashMap<String, f64>,
) -> Vec<(f64, ScanItem)> {
    if scored.is_empty() {
        return Vec::new();
    }
    let bw = |item: &ScanItem| -> f64 {
        let key = item.1.to_lowercase();
        bw_by_mode.get(&key).copied().unwrap_or(12_500.0).max(1000.0)
    };
    let mut selected: Vec<(f64, ScanItem)> = Vec::new();
    let count = scored.len();
    for i in 0..count {
        let (snr, item) = &scored[i];
        let freq = item.0;
        let radius = channel_guard_hz(bw(item));
        let mut is_peak = true;
        let mut j = i;
        while j > 0 {
            j -= 1;
            let other = &scored[j];
            if (freq as i64 - other.1 .0 as i64) as f64 <= radius {
                if other.0 > *snr || (other.0 == *snr && other.1 .0 < freq) {
                    is_peak = false;
                    break;
                }
            } else {
                break;
            }
        }
        if !is_peak {
            continue;
        }
        let mut j = i + 1;
        while j < count {
            let other = &scored[j];
            if (other.1 .0 as i64 - freq as i64) as f64 <= radius {
                if other.0 > *snr {
                    is_peak = false;
                    break;
                }
            } else {
                break;
            }
            j += 1;
        }
        if is_peak {
            selected.push((*snr, item.clone()));
        }
    }
    selected.sort_by(|a, b| {
        b.0.partial_cmp(&a.0)
            .unwrap_or(std::cmp::Ordering::Equal)
            .then(a.1 .0.cmp(&b.1 .0))
    });
    selected
}

/// Keep local SNR maxima above threshold (one peak per signal cluster).
pub fn pick_peak_candidates(
    scored: &[(f64, ScanItem)],
    bw_by_mode: &HashMap<String, f64>,
) -> Vec<ScanItem> {
    let mut ranked = rank_peak_candidates(scored, bw_by_mode);
    ranked.sort_by_key(|(_, item)| item.0);
    ranked.into_iter().map(|(_, item)| item).collect()
}

/// Number of FFT bins used by [`band_search_peaks`] for a span and channel
/// bandwidth. Kept as a helper so tests can verify the bin->Hz mapping.
pub fn band_search_fft_bins(n_samples: usize, sample_rate: f64, channel_bw_hz: f64) -> usize {
    if n_samples < 256 || !(sample_rate > 0.0) || !channel_bw_hz.is_finite() || channel_bw_hz <= 0.0 {
        return 0;
    }
    let bw = channel_bw_hz.max(500.0);
    let target_bin = (bw / 8.0).clamp(400.0, 8000.0);
    let wanted = ((sample_rate / target_bin).ceil() as usize).max(256);
    let mut nfft = 256usize;
    while nfft < wanted && nfft < 16384 {
        nfft <<= 1;
    }
    if nfft > n_samples {
        let bit_len = usize::BITS - n_samples.leading_zeros();
        let exp = (bit_len as i32 - 1).max(6) as u32;
        nfft = 1usize << exp;
        if nfft > 16384 {
            nfft = 16384;
        }
        if nfft < 64 {
            return 0;
        }
    }
    nfft
}

/// Map an fftshifted PSD bin index to an absolute frequency in Hz.
/// Bin `nfft/2` is the LO center (0 Hz offset); bins above it are positive
/// offsets, matching the `(k + nfft/2) % nfft` shift used by the PSD code.
pub fn band_search_bin_to_hz(center_hz: u64, bin: usize, nfft: usize, sample_rate: f64) -> f64 {
    if nfft == 0 {
        return center_hz as f64;
    }
    let offset = (bin as f64 - (nfft / 2) as f64) * sample_rate / nfft as f64;
    center_hz as f64 + offset
}

/// Refine a displayed-panorama peak with the raw-IQ fine PSD.
///
/// The displayed bin only localizes the signal to `coarse_offset_hz ±
/// coarse_bin_hz/2`, and for a wide signal (WFM hump) the tallest displayed
/// bin can sit anywhere inside the hump. The channel window (`width` fine
/// bins) is therefore slid over `coarse_offset_hz ± (coarse_bin_hz/2 +
/// channel half-width)` and placed where it captures the most noise-subtracted
/// power; the power centroid inside that window then gives the channel
/// frequency. Returns the offset from the LO in Hz.
fn refine_band_peak(
    clean: &[f64],
    coarse_offset_hz: f64,
    coarse_bin_hz: f64,
    width: usize,
    noise_bin: f64,
    bin_hz: f64,
) -> f64 {
    let n = clean.len();
    let half = n / 2;
    let max_idx = n.saturating_sub(1) as i64;
    let width = width.max(1).min(n);
    let mut prefix = vec![0.0f64; n + 1];
    for i in 0..n {
        prefix[i + 1] = prefix[i] + (clean[i] - noise_bin).max(0.0);
    }
    let half_width_hz = (width as f64) * bin_hz / 2.0;
    let search_lo = coarse_offset_hz - coarse_bin_hz / 2.0 - half_width_hz;
    let search_hi = coarse_offset_hz + coarse_bin_hz / 2.0 + half_width_hz;
    let lo_c = ((search_lo / bin_hz).round() as i64 + half as i64).clamp(0, max_idx) as usize;
    let hi_c = ((search_hi / bin_hz).round() as i64 + half as i64).clamp(0, max_idx) as usize;
    // 1. Place the channel window where it captures the most power near the
    //    displayed peak (centres the window on a wide hump).
    let mut bin = lo_c as f64;
    let mut best_power = f64::NEG_INFINITY;
    for c in lo_c..=hi_c {
        let left = c.saturating_sub(width / 2);
        let right = (left + width).min(n);
        let left = right.saturating_sub(width);
        let power = prefix[right] - prefix[left];
        if power > best_power {
            best_power = power;
            bin = c as f64;
        }
    }
    // 2. Power centroid of the channel window around the best position.
    for _ in 0..2 {
        let ic = bin.round().clamp(0.0, max_idx as f64) as usize;
        let left = ic.saturating_sub(width / 2);
        let right = (left + width).min(n);
        let left = right.saturating_sub(width);
        let mut num = 0.0;
        let mut den = 0.0;
        for (j, value) in clean.iter().enumerate().take(right).skip(left) {
            let w = (value - noise_bin).max(0.0);
            if w > 0.0 {
                num += j as f64 * w;
                den += w;
            }
        }
        if den <= 0.0 {
            break;
        }
        let next = num / den;
        if (next - bin).abs() < 0.005 {
            bin = next;
            break;
        }
        bin = next;
    }
    let max_offset = half as f64 * bin_hz;
    ((bin - half as f64) * bin_hz).clamp(-max_offset, max_offset)
}

/// Fine Welch PSD used ONLY to refine the frequency of peaks detected on the
/// displayed panorama (location/centroid, never the height or threshold).
/// Returns `(fftshifted_psd, noise_bin)`.
fn band_search_fine_psd(iq: &[Complex32], nfft: usize) -> Option<(Vec<f64>, f64)> {
    let n_samples = iq.len();
    if nfft < 64 || n_samples < nfft {
        return None;
    }
    let segments = 32usize.min(n_samples / nfft);
    if segments < 1 {
        return None;
    }
    let window: Vec<f32> = (0..nfft)
        .map(|k| {
            (0.5 - 0.5
                * (std::f64::consts::TAU * k as f64 / (nfft - 1) as f64).cos()) as f32
        })
        .collect();
    let mut planner = FftPlanner::<f32>::new();
    let fft = planner.plan_fft_forward(nfft);
    let mut psd = vec![0.0f64; nfft];
    let mut buf: Vec<Complex32> = vec![Complex32::new(0.0, 0.0); nfft];
    for seg in 0..segments {
        let base = seg * nfft;
        let mut mean_re = 0.0f64;
        let mut mean_im = 0.0f64;
        for k in 0..nfft {
            mean_re += iq[base + k].re as f64;
            mean_im += iq[base + k].im as f64;
        }
        mean_re /= nfft as f64;
        mean_im /= nfft as f64;
        for k in 0..nfft {
            let re = ((iq[base + k].re as f64 - mean_re) as f32) * window[k];
            let im = ((iq[base + k].im as f64 - mean_im) as f32) * window[k];
            buf[k] = Complex32::new(re, im);
        }
        fft.process(&mut buf);
        for k in 0..nfft {
            let j = (k + nfft / 2) % nfft;
            let re = buf[k].re as f64;
            let im = buf[k].im as f64;
            psd[j] += re * re + im * im;
        }
    }
    for v in psd.iter_mut() {
        *v /= segments as f64;
    }
    // Robust noise-floor estimate per bin (10th percentile + chi-square).
    let p_low = analysis::percentile(&psd, 10.0);
    let df = (2.0 * segments as f64).max(2.0);
    let z_low = -1.2815515655446004f64;
    let base_q = 1.0 - 2.0 / (9.0 * df) + z_low * (2.0 / (9.0 * df)).sqrt();
    let q_low = df * base_q * base_q * base_q;
    let noise_bin = p_low * (df / q_low.max(1e-9));
    if !noise_bin.is_finite() || noise_bin <= 1e-30 {
        return None;
    }
    Some((psd, noise_bin))
}

/// Full-span peak finder used by `band_search`.
///
/// Peak detection and the reported SNR use the DISPLAYED panorama
/// (`spectrum` = the exact `chunk.spectrum` bytes sent to the
/// waterfall/spectrum plot): local maxima of the relative-dB bins whose
/// visible height reaches `threshold_db` above the 0-dB noise baseline. The
/// DC artifact (±2 bins) and the outermost bins are ignored. The raw IQ is
/// still used, but only with a finer Welch PSD (`band_search_fft_bins`) to
/// locate the strongest fine bin inside the displayed bin and refine the
/// frequency by its channel power centroid, so narrow signals are tuned
/// accurately even when the display bin is much wider than the signal. The
/// returned score is re-measured on the displayed panorama at the refined
/// frequency (the visible peak height in the channel window).
///
/// Peaks are deduplicated with a guard of `max(channel_bw_hz * 0.55,
/// display_bin_hz)` (which also merges plateaus/neighbour bins of one
/// displayed peak) and the reported frequency is clamped to the valid range.
///
/// Returns `(visible_peak_db, freq_hz)` sorted strongest first (ties by
/// frequency; strong peaks saturate at `SPECTRUM_HI_DB` on the display).
pub fn band_search_peaks(
    iq: &[Complex32],
    spectrum: &[u8],
    center_hz: u64,
    sample_rate: f64,
    spectrum_span_hz: f64,
    channel_bw_hz: f64,
    threshold_db: f64,
) -> Vec<(f64, u64)> {
    let n = spectrum.len();
    let disp_span = if spectrum_span_hz.is_finite() && spectrum_span_hz > 0.0 {
        spectrum_span_hz
    } else {
        sample_rate
    };
    if n < 8 || iq.len() < 64 || !(sample_rate > 0.0) || !(disp_span > 0.0)
        || !(channel_bw_hz > 0.0)
    {
        return Vec::new();
    }
    let disp_bin_hz = disp_span / n as f64;
    let bw = channel_bw_hz.max(500.0);
    let guard_hz = channel_guard_hz(bw).max(disp_bin_hz);
    let dc = n / 2;
    let edge = if n >= 16 { 2 } else { 1 };
    // 1. Local maxima on the displayed relative-dB bins.
    let mut coarse: Vec<(f64, usize)> = Vec::new();
    for i in edge..n - edge {
        if n >= 16 && (i as i64 - dc as i64).abs() <= 2 {
            continue;
        }
        let v = spectrum[i];
        if v < spectrum[i - 1] || v < spectrum[i + 1] {
            continue;
        }
        let height = spectrum_byte_to_db(v);
        if height.is_finite() && height >= threshold_db {
            coarse.push((height, i));
        }
    }
    if coarse.is_empty() {
        return Vec::new();
    }
    coarse.sort_by(|a, b| {
        b.0.partial_cmp(&a.0)
            .unwrap_or(std::cmp::Ordering::Equal)
            .then(a.1.cmp(&b.1))
    });

    // Fine PSD for frequency refinement (lazy: only when there is a peak).
    let nfft = band_search_fft_bins(iq.len(), sample_rate, bw);
    let fine = if nfft >= 64 {
        band_search_fine_psd(iq, nfft)
    } else {
        None
    };
    let fine_bin_hz = if nfft > 0 {
        sample_rate / nfft as f64
    } else {
        1.0
    };
    let fine_width = if nfft > 0 {
        ((bw / sample_rate * nfft as f64).round_ties_even() as usize)
            .max(1)
            .min(nfft)
    } else {
        1
    };

    let mut accepted: Vec<(f64, u64)> = Vec::new();
    for (height, bin) in coarse {
        let coarse_offset = (bin as f64 - dc as f64) * disp_bin_hz;
        let offset_hz = match fine.as_ref() {
            Some((clean, noise_bin)) => {
                refine_band_peak(clean, coarse_offset, disp_bin_hz, fine_width, *noise_bin, fine_bin_hz)
            }
            None => coarse_offset,
        };
        let freq = center_hz as f64 + offset_hz;
        if !freq.is_finite() || !(100_000.0..=9_000_000_000.0).contains(&freq) {
            continue;
        }
        let freq_u = freq.round() as u64;
        if accepted
            .iter()
            .any(|(_, other)| (freq_u as i64 - *other as i64).unsigned_abs() as f64 <= guard_hz)
        {
            continue;
        }
        // Report the height actually visible at the refined frequency.
        let Some((score, _)) =
            displayed_channel_peak_db(spectrum, center_hz, disp_span, freq_u, bw)
        else {
            continue;
        };
        if !score.is_finite() || score < threshold_db {
            continue;
        }
        // Report the channel-window peak at the refined frequency (same scale
        // as the plot); never less than the detected local maximum.
        let score = score.max(height);
        accepted.push((score, freq_u));
    }
    accepted.sort_by(|a, b| {
        b.0.partial_cmp(&a.0)
            .unwrap_or(std::cmp::Ordering::Equal)
            .then(a.1.cmp(&b.1))
    });
    accepted
}

/// Demodulate one live batch until all channels are done. Returns interrupted.
#[allow(clippy::too_many_arguments)]
async fn run_channel_batch(
    engine: &Arc<Engine>,
    transport: &Arc<dyn SdrDevice>,
    direct_read: bool,
    center: u64,
    sample_rate: u32,
    iq_scale: f64,
    batch: &[ScanItem],
) -> Result<bool, String> {
    if batch.is_empty() {
        return Ok(false);
    }
    let mut channels: Vec<WidebandChannel> = Vec::with_capacity(batch.len());
    for (freq, mode, name) in batch {
        channels.push(
            WidebandChannel::new(
                engine.clone(),
                *freq,
                mode.clone(),
                name.clone(),
                center,
                sample_rate,
                iq_scale,
            )
            .await,
        );
    }
    let dwell_s = (config::global()
        .wideband_scan_dwell_ms
        .load(Ordering::Relaxed) as f64
        / 1000.0)
        .max(0.05);
    let mut idle_since = Instant::now();
    let mut idle_blocks = 0u32;
    let mut last_state_emit: Option<Instant> = None;
    let mut interrupted = false;
    let mut run_res: Result<(), String> = Ok(());
    loop {
        if engine.abort_flag().await {
            break;
        }
        let (chunk, iq) = match read_iq_block(engine, transport, direct_read).await {
            Ok(ReadOutcome::Iq(chunk, iq)) => (chunk, iq),
            Ok(ReadOutcome::Skip) => continue,
            Ok(ReadOutcome::Interrupted) => {
                interrupted = true;
                break;
            }
            Err(e) => {
                run_res = Err(e);
                break;
            }
        };
        let targets: Vec<usize> = channels
            .iter()
            .enumerate()
            .filter(|(_, ch)| !(ch.state == "idle" && ch.visit_done))
            .map(|(idx, _)| idx)
            .collect();
        let results = match demod_channels(&channels, &targets, &iq).await {
            Ok(r) => r,
            Err(e) => {
                run_res = Err(e);
                break;
            }
        };
        engine.emit_spectrum(&chunk).await;
        let now = Instant::now();
        for (&idx, result) in targets.iter().zip(results.iter()) {
            if let Err(e) = channels[idx].process(&chunk, result, now).await {
                run_res = Err(e);
                break;
            }
        }
        if run_res.is_err() {
            break;
        }
        let activity_changed =
            engine.update_active_channels(active_channel_infos(&channels, false));
        let active_any = channels.iter().any(|ch| ch.state != "idle");
        let confirmed_any = channels.iter().any(|ch| ch.state == "recording");
        let new_state = if confirmed_any { "recording" } else { "scanning" };
        let state_changed = engine.set_run_state(new_state).await;
        let activity_emit =
            activity_changed && engine.activity_emit_due(ACTIVITY_EMIT_MIN_INTERVAL);
        if state_changed || activity_emit {
            engine.emit_state().await;
            last_state_emit = Some(now);
        } else if last_state_emit
            .map(|t| now.saturating_duration_since(t) >= Duration::from_millis(500))
            .unwrap_or(true)
        {
            engine.emit_state().await;
            last_state_emit = Some(now);
        }
        if active_any {
            idle_since = now;
            idle_blocks = 0;
        } else {
            idle_blocks += 1;
            if idle_blocks >= 3
                && now.saturating_duration_since(idle_since).as_secs_f64() >= dwell_s
            {
                break;
            }
        }
    }
    for channel in channels.iter_mut() {
        channel.abort().await;
    }
    engine.update_active_channels(Vec::new());
    if let Err(e) = run_res {
        return Err(e);
    }
    Ok(interrupted || engine.abort_flag().await)
}

/// Peak-mode wideband scan with a continuous observation/decide pipeline.
#[allow(clippy::too_many_arguments)]
async fn scan_tile_peak_mode(
    engine: &Arc<Engine>,
    transport: &Arc<dyn SdrDevice>,
    direct_read: bool,
    center: u64,
    sample_rate: u32,
    iq_scale: f64,
    plan_items: &[ScanItem],
    persistent: bool,
    visit_seconds: Option<f64>,
) -> Result<(), String> {
    let mut unique: Vec<ScanItem> = Vec::new();
    let mut seen: HashSet<ScanItem> = HashSet::new();
    let mut sorted_items: Vec<ScanItem> = plan_items.to_vec();
    sorted_items.sort_by_key(|it| it.0);
    for (freq, mode, name) in sorted_items {
        let mode = if mode.is_empty() { "nfm".to_string() } else { mode };
        let key = (freq, mode, name);
        if seen.contains(&key) {
            continue;
        }
        seen.insert(key.clone());
        unique.push(key);
    }
    if unique.is_empty() {
        return Ok(());
    }
    let mut bw_by_mode: HashMap<String, f64> = HashMap::new();
    for (_freq, mode, _name) in &unique {
        if bw_by_mode.contains_key(mode) {
            continue;
        }
        let bw = engine.mode_bandwidth_hz(mode).await;
        let bw = if bw == 0 { 12_500 } else { bw } as f64;
        bw_by_mode.insert(mode.clone(), bw);
    }
    let prepared: Vec<(u64, String, Option<String>, f64)> = unique
        .iter()
        .map(|(freq, mode, name)| {
            (
                *freq,
                mode.clone(),
                name.clone(),
                bw_by_mode.get(mode).copied().unwrap_or(12_500.0),
            )
        })
        .collect();
    let observe_s = (config::global().wideband_peak_observe_ms() as f64 / 1000.0).max(0.05);
    let max_channels =
        (config::global().wideband_scan_channels.load(Ordering::Relaxed) as usize).max(1);
    let noise_gate = config::global().noise_gate();
    let rf = if noise_gate {
        Some(config::global().record_filter())
    } else {
        None
    };
    let idle_timeout_s = candidate_hold_s(rf.as_ref()) + 0.5;
    let busy_extra_s = tile_busy_extra_s(engine);
    let mut active: Vec<WidebandChannel> = Vec::new();
    let mut record_cooldown: HashMap<u64, Instant> = HashMap::new();
    let started = Instant::now();
    let mut last_observe: Option<Instant> = None;
    let mut last_state_emit: Option<Instant> = None;
    // Latest displayed panorama `(bytes, span_hz)` — the exact bytes
    // `chunk.spectrum` sends to the waterfall. Candidate selection scores
    // this spectrum, so `spectral_snr` is the visible peak height above the
    // 0-dB noise baseline. Devices may only attach a panorama every N blocks
    // (spectrum pacing); the last displayed row is reused until a new one
    // arrives, just like the unchanged waterfall the user is looking at.
    let mut last_spectrum: Option<(Vec<u8>, f64)> = None;
    let mut run_res: Result<(), String> = Ok(());
    engine.emit_state().await;

    loop {
        if engine.abort_flag().await {
            break;
        }
        // Re-read the live profile squelch every iteration: a raised
        // threshold drops below-threshold candidates right away (recordings
        // keep running), without waiting for a profile reload.
        if !active.is_empty() {
            let squelch = engine.profile().squelch_db;
            drop_candidates_below_squelch(&mut active, squelch).await;
        }
        let now = Instant::now();
        if !persistent {
            if let Some(visit) = visit_seconds {
                let elapsed = now.saturating_duration_since(started).as_secs_f64();
                // Only a confirmed recording extends the visit; mere
                // candidates never park the tile on a repeating peak.
                let recording = active.iter().any(|ch| ch.state == "recording");
                if visit_expired(elapsed, visit, busy_extra_s, recording) {
                    // Visit is up: drop pending candidates (temp clip
                    // discarded, no signal_start/end) and move on.
                    abort_pending_candidates(&mut active).await;
                    break;
                }
            }
        }
        let (chunk, iq) = match read_iq_block(engine, transport, direct_read).await {
            Ok(ReadOutcome::Iq(chunk, iq)) => (chunk, iq),
            Ok(ReadOutcome::Skip) => continue,
            Ok(ReadOutcome::Interrupted) => break,
            Err(e) => {
                run_res = Err(e);
                break;
            }
        };
        let now = Instant::now();
        if let Some(spec) = chunk.spectrum.as_ref().filter(|s| !s.is_empty()) {
            let span = if chunk.spectrum_span_hz > 0.0 {
                chunk.spectrum_span_hz
            } else {
                sample_rate as f64
            };
            last_spectrum = Some((spec.clone(), span));
        }
        // 1. Feed every active candidate/recording channel this block.
        if !active.is_empty() {
            let states_before: Vec<&'static str> = active.iter().map(|ch| ch.state).collect();
            let targets: Vec<usize> = active
                .iter()
                .enumerate()
                .filter(|(_, ch)| !(ch.state == "idle" && ch.visit_done))
                .map(|(i, _)| i)
                .collect();
            if let Err(e) =
                feed_active_channels(&mut active, &targets, &chunk, &iq, now).await
            {
                run_res = Err(e);
                break;
            }
            // Finished recordings AND rejected candidates both cool down so
            // the same station/static peak is not re-picked on the very next
            // pass: a rejected candidate must not occupy a slot forever.
            for (i, channel) in active.iter().enumerate() {
                if states_before[i] != "idle" && channel.state == "idle" {
                    record_cooldown
                        .insert(channel.freq, now + Duration::from_millis(1500));
                }
            }
        }
        // 2. Waterfall/panorama keeps its cadence.
        engine.emit_spectrum(&chunk).await;
        // 3. Reap decided channels.
        if !active.is_empty() {
            active.retain(|channel| {
                channel.state != "idle"
                    || (!channel.visit_done
                        && now.saturating_duration_since(channel.created_at).as_secs_f64()
                            < idle_timeout_s)
            });
        }
        // 4. Engine state reflects accepted recordings only.
        let activity_changed =
            engine.update_active_channels(active_channel_infos(&active, false));
        let confirmed_any = active.iter().any(|ch| ch.state == "recording");
        let new_state = if confirmed_any { "recording" } else { "scanning" };
        let state_changed = engine.set_run_state(new_state).await;
        let activity_emit =
            activity_changed && engine.activity_emit_due(ACTIVITY_EMIT_MIN_INTERVAL);
        if state_changed || activity_emit {
            engine.emit_state().await;
            last_state_emit = Some(now);
        } else if last_state_emit
            .map(|t| now.saturating_duration_since(t) >= Duration::from_millis(500))
            .unwrap_or(true)
        {
            engine.emit_state().await;
            last_state_emit = Some(now);
        }
        // 5. Fresh peak snapshot; fill free channel slots.
        let due = last_observe
            .map(|t| now.saturating_duration_since(t).as_secs_f64() >= observe_s)
            .unwrap_or(true);
        if due {
            // Wait for the first displayed panorama of the tile.
            let Some((spectrum, span_hz)) = last_spectrum.as_ref() else {
                continue;
            };
            // In a time-limited tile only start a candidate when a full
            // recording (plus confirmation hold) still fits before the visit
            // deadline; otherwise it would be cut short at the tile boundary.
            let elapsed = now.saturating_duration_since(started).as_secs_f64();
            if !persistent {
                if let Some(visit) = visit_seconds {
                    if !recording_fits_visit(
                        elapsed,
                        visit,
                        busy_extra_s,
                        candidate_hold_s(rf.as_ref()),
                        effective_max_record_s(engine),
                    ) {
                        continue;
                    }
                }
            }
            last_observe = Some(now);
            let free = max_channels.saturating_sub(active.len());
            if free == 0 {
                continue;
            }
            // Fresh squelch for this selection pass, never a value captured
            // when the tile started. Scores come from the displayed panorama:
            // a channel is selected only when its visible peak reaches the
            // squelch line, and `spectral_snr` is that visible peak height.
            let threshold = engine.profile().squelch_db;
            let scored = spectrum_channel_scores(
                spectrum.as_slice(),
                center,
                *span_hz,
                &prepared,
                threshold,
            );
            let ranked = rank_peak_candidates(&scored, &bw_by_mode);
            let mut added = 0usize;
            let disp_bins = spectrum.len().max(1);
            let disp_bin_hz = *span_hz / disp_bins as f64;
            let mut fine_cache: HashMap<usize, Option<(Vec<f64>, f64)>> = HashMap::new();
            for (snr, item) in ranked {
                if added >= free {
                    break;
                }
                if !snr.is_finite() || snr < threshold {
                    continue;
                }
                let (freq, mode, name) = item;
                let bw = bw_by_mode
                    .get(&mode.to_lowercase())
                    .copied()
                    .unwrap_or(12_500.0)
                    .max(1000.0);
                let guard = channel_guard_hz(bw);
                if record_cooldown
                    .get(&freq)
                    .map(|until| *until > now)
                    .unwrap_or(false)
                {
                    continue;
                }
                let mut cand_freq = freq;
                // Wide spans with few display bins (e.g. 50 MHz / 1024 =
                // 48.8 kHz per bin) cannot localise a narrow channel to its
                // passband; refine the displayed peak on the raw-IQ fine PSD
                // before demodulating it.
                if disp_bin_hz > bw * 0.5 {
                    if let Some((_, _, centre_bin)) = displayed_channel_peak_info(
                        spectrum.as_slice(),
                        center,
                        *span_hz,
                        freq as f64,
                        bw,
                    ) {
                        let nfft = band_search_fft_bins(iq.len(), sample_rate as f64, bw);
                        if nfft >= 64 {
                            let fine = fine_cache
                                .entry(nfft)
                                .or_insert_with(|| band_search_fine_psd(&iq, nfft));
                            if let Some((clean, noise_bin)) = fine.as_ref() {
                                let fine_bin_hz = sample_rate as f64 / nfft as f64;
                                let width = ((bw / sample_rate as f64 * nfft as f64).round()
                                    as usize)
                                    .max(1);
                                let coarse_offset =
                                    (centre_bin - disp_bins as f64 / 2.0) * disp_bin_hz;
                                let refined = refine_band_peak(
                                    clean,
                                    coarse_offset,
                                    disp_bin_hz,
                                    width,
                                    *noise_bin,
                                    fine_bin_hz,
                                );
                                let rf = (center as f64 + refined).round();
                                if rf > 0.0
                                    && (rf - freq as f64).abs() <= disp_bin_hz.max(bw)
                                {
                                    cand_freq = rf as u64;
                                }
                            }
                        }
                    }
                }
                if active
                    .iter()
                    .any(|ch| ((ch.freq as i64 - cand_freq as i64).abs() as f64) < guard)
                {
                    continue;
                }
                let mut channel = WidebandChannel::new(
                    engine.clone(),
                    cand_freq,
                    mode,
                    name,
                    center,
                    sample_rate,
                    iq_scale,
                )
                .await;
                channel.created_at = Instant::now();
                channel.spectral_snr = Some(snr);
                active.push(channel);
                added += 1;
            }
        }
    }
    for channel in active.iter_mut() {
        channel.abort().await;
    }
    engine.update_active_channels(Vec::new());
    run_res
}

/// Full-span peak-search loop for one `band_search` entry: finds arbitrary
/// signals across the whole receiver span and feeds the usual wideband
/// candidate/recording state machine at each peak frequency.
#[allow(clippy::too_many_arguments)]
async fn scan_band_search_mode(
    engine: &Arc<Engine>,
    transport: &Arc<dyn SdrDevice>,
    direct_read: bool,
    center: u64,
    sample_rate: u32,
    iq_scale: f64,
    tile: &BandSearchTile,
    persistent: bool,
    visit_seconds: Option<f64>,
) -> Result<(), String> {
    let mode = if tile.mode.is_empty() {
        "nfm".to_string()
    } else {
        tile.mode.clone()
    };
    let bw = (engine.mode_bandwidth_hz(&mode).await as f64).max(1000.0);
    let guard_hz = channel_guard_hz(bw);
    let observe_s =
        (config::global().wideband_peak_observe_ms() as f64 / 1000.0).max(0.05);
    let max_channels =
        (config::global().wideband_scan_channels.load(Ordering::Relaxed) as usize).max(1);
    let noise_gate = config::global().noise_gate();
    let rf = if noise_gate {
        Some(config::global().record_filter())
    } else {
        None
    };
    let idle_timeout_s = candidate_hold_s(rf.as_ref()) + 0.5;
    let busy_extra_s = tile_busy_extra_s(engine);
    let info = transport.info();
    let min_freq = info.min_freq;
    let max_freq = if info.max_freq == 0 {
        9_000_000_000
    } else {
        info.max_freq
    };
    let mut active: Vec<WidebandChannel> = Vec::new();
    let mut record_cooldown: HashMap<u64, Instant> = HashMap::new();
    let started = Instant::now();
    let mut last_observe: Option<Instant> = None;
    let mut last_state_emit: Option<Instant> = None;
    // Latest displayed panorama `(bytes, span_hz)` — the exact bytes sent to
    // the waterfall; peak detection/height use this displayed spectrum.
    let mut last_spectrum: Option<(Vec<u8>, f64)> = None;
    // Discard the first blocks after retuning: they may still carry stale
    // USB/queue samples from before the tune and would map to phantom peaks.
    let mut warmup_blocks = 0u32;
    let mut run_res: Result<(), String> = Ok(());
    engine.emit_state().await;

    loop {
        if engine.abort_flag().await {
            break;
        }
        // Re-read the live profile squelch every iteration: a raised
        // threshold drops below-threshold candidates right away (recordings
        // keep running), without waiting for a profile reload.
        if !active.is_empty() {
            let squelch = engine.profile().squelch_db;
            drop_candidates_below_squelch(&mut active, squelch).await;
        }
        let now = Instant::now();
        if !persistent {
            if let Some(visit) = visit_seconds {
                let elapsed = now.saturating_duration_since(started).as_secs_f64();
                // Only a confirmed recording extends the band-search visit;
                // pending candidates are dropped when the visit is over.
                let recording = active.iter().any(|ch| ch.state == "recording");
                if visit_expired(elapsed, visit, busy_extra_s, recording) {
                    abort_pending_candidates(&mut active).await;
                    break;
                }
            }
        }
        let (chunk, iq) = match read_iq_block(engine, transport, direct_read).await {
            Ok(ReadOutcome::Iq(chunk, iq)) => (chunk, iq),
            Ok(ReadOutcome::Skip) => continue,
            Ok(ReadOutcome::Interrupted) => break,
            Err(e) => {
                run_res = Err(e);
                break;
            }
        };
        let now = Instant::now();
        if let Some(spec) = chunk.spectrum.as_ref().filter(|s| !s.is_empty()) {
            let span = if chunk.spectrum_span_hz > 0.0 {
                chunk.spectrum_span_hz
            } else {
                sample_rate as f64
            };
            last_spectrum = Some((spec.clone(), span));
        }
        if warmup_blocks < 2 {
            warmup_blocks += 1;
            engine.emit_spectrum(&chunk).await;
            continue;
        }
        // 1. Feed every active candidate/recording channel this block.
        if !active.is_empty() {
            let states_before: Vec<&'static str> = active.iter().map(|ch| ch.state).collect();
            let targets: Vec<usize> = active
                .iter()
                .enumerate()
                .filter(|(_, ch)| !(ch.state == "idle" && ch.visit_done))
                .map(|(i, _)| i)
                .collect();
            if let Err(e) =
                feed_active_channels(&mut active, &targets, &chunk, &iq, now).await
            {
                run_res = Err(e);
                break;
            }
            // Finished recordings and rejected candidates both cool down so
            // the same station is not re-picked before the cooldown expires.
            for (i, channel) in active.iter().enumerate() {
                if states_before[i] != "idle" && channel.state == "idle" {
                    record_cooldown
                        .insert(channel.freq, now + Duration::from_millis(1500));
                }
            }
        }
        // 2. Waterfall/panorama keeps its cadence.
        engine.emit_spectrum(&chunk).await;
        // 3. Reap decided channels.
        if !active.is_empty() {
            active.retain(|channel| {
                channel.state != "idle"
                    || (!channel.visit_done
                        && now.saturating_duration_since(channel.created_at).as_secs_f64()
                            < idle_timeout_s)
            });
        }
        // 4. Engine state reflects accepted recordings only.
        let activity_changed =
            engine.update_active_channels(active_channel_infos(&active, true));
        let confirmed_any = active.iter().any(|ch| ch.state == "recording");
        let new_state = if confirmed_any { "recording" } else { "scanning" };
        let state_changed = engine.set_run_state(new_state).await;
        let activity_emit =
            activity_changed && engine.activity_emit_due(ACTIVITY_EMIT_MIN_INTERVAL);
        if state_changed || activity_emit {
            engine.emit_state().await;
            last_state_emit = Some(now);
        } else if last_state_emit
            .map(|t| now.saturating_duration_since(t) >= Duration::from_millis(500))
            .unwrap_or(true)
        {
            engine.emit_state().await;
            last_state_emit = Some(now);
        }
        // 5. Full-span peak search every observe interval; fill free slots.
        let due = last_observe
            .map(|t| now.saturating_duration_since(t).as_secs_f64() >= observe_s)
            .unwrap_or(true);
        if due {
            // Wait for the first displayed panorama of the tile.
            let Some((spectrum, span_hz)) = last_spectrum.as_ref() else {
                continue;
            };
            // In a time-limited tile only start a candidate when a full
            // recording (plus confirmation hold) still fits before the visit
            // deadline; otherwise it would be cut short at the tile boundary.
            let elapsed = now.saturating_duration_since(started).as_secs_f64();
            if !persistent {
                if let Some(visit) = visit_seconds {
                    if !recording_fits_visit(
                        elapsed,
                        visit,
                        busy_extra_s,
                        candidate_hold_s(rf.as_ref()),
                        effective_max_record_s(engine),
                    ) {
                        continue;
                    }
                }
            }
            last_observe = Some(now);
            let free = max_channels.saturating_sub(active.len());
            if free == 0 {
                continue;
            }
            // Fresh squelch for this selection pass, never a value captured
            // when the tile started. Peaks and their heights come from the
            // displayed panorama; raw IQ only refines the frequency.
            let threshold = engine.profile().squelch_db;
            let iq_for_peaks = iq.clone();
            let spectrum_for_peaks = spectrum.clone();
            let span_hz = *span_hz;
            let peaks = tokio::task::spawn_blocking(move || {
                band_search_peaks(
                    iq_for_peaks.as_slice(),
                    spectrum_for_peaks.as_slice(),
                    center,
                    sample_rate as f64,
                    span_hz,
                    bw,
                    threshold,
                )
            })
            .await
            .map_err(|e| format!("band search peak worker failed: {e}"))?;
            let mut added = 0usize;
            for (snr, freq) in peaks {
                if added >= free {
                    break;
                }
                if !snr.is_finite() || snr < threshold {
                    continue;
                }
                if freq < min_freq || freq > max_freq {
                    continue;
                }
                if engine.is_ignored(freq) {
                    continue;
                }
                let cooled = record_cooldown.iter().any(|(f, until)| {
                    *until > now
                        && (*f as i64 - freq as i64).unsigned_abs() as f64 <= guard_hz
                });
                if cooled {
                    continue;
                }
                if active
                    .iter()
                    .any(|ch| ((ch.freq as i64 - freq as i64).unsigned_abs() as f64) < guard_hz)
                {
                    continue;
                }
                let mut channel = WidebandChannel::new(
                    engine.clone(),
                    freq,
                    mode.clone(),
                    tile.name.clone(),
                    center,
                    sample_rate,
                    iq_scale,
                )
                .await;
                channel.created_at = Instant::now();
                channel.spectral_snr = Some(snr);
                active.push(channel);
                added += 1;
            }
        }
    }
    for channel in active.iter_mut() {
        channel.abort().await;
    }
    engine.update_active_channels(Vec::new());
    run_res
}

/// Full-span "band search" pass for one configured frequency: the receiver
/// is tuned to `tile.freq` as LO center with the full current receiver span,
/// and any signal found anywhere in `±span/2` is recorded at its actual
/// frequency. Falls back to a normal single-channel scan when no
/// wideband-capable receiver is available.
pub async fn scan_band_search(
    engine: &Arc<Engine>,
    tile: &BandSearchTile,
    persistent: bool,
    visit_seconds: Option<f64>,
) -> Result<(), String> {
    let mode = if tile.mode.is_empty() {
        "nfm".to_string()
    } else {
        tile.mode.clone()
    };
    let source = match wideband_source(engine) {
        Some(src) => src,
        None => {
            engine.channel(tile.freq, mode, tile.name.clone()).await?;
            return Ok(());
        }
    };
    let dev = engine.device.clone();
    let mut transport: Arc<dyn SdrDevice> = dev.clone();
    let mut owned_view: Option<Arc<dyn SdrDevice>> = None;
    if let Some(entries) = dev.wideband_slot_entries() {
        let entry = entries
            .iter()
            .find(|e| e.connected && Arc::ptr_eq(&e.source, &source))
            .cloned();
        let Some(entry) = entry else {
            engine.channel(tile.freq, mode, tile.name.clone()).await?;
            return Ok(());
        };
        let view = match entry
            .slot_key
            .and_then(|key| dev.wideband_slot_view(key))
        {
            Some(view) => view,
            None => {
                engine.channel(tile.freq, mode, tile.name.clone()).await?;
                return Ok(());
            }
        };
        transport = view.clone();
        owned_view = Some(view);
        transport.open().await?;
    }

    let sample_rate = wideband_span_hz(&source, engine) as u32;
    let iq_scale = source.input_iq_scale();
    // Park the LO at the configured entry frequency, respecting the
    // receiver's tuning range.
    let mut center = tile.freq;
    let dev_info = source.info();
    if dev_info.min_freq > 0 && dev_info.max_freq >= dev_info.min_freq {
        center = center.clamp(dev_info.min_freq, dev_info.max_freq);
    }
    let span_f = sample_rate as f64;
    let guard = ActivityGuard::new(engine);
    engine.set_scan_tile(ScanTileInfo {
        center_hz: center,
        span_hz: span_f,
        low_hz: (center as f64 - span_f / 2.0).max(0.0),
        high_hz: center as f64 + span_f / 2.0,
        band_search: true,
        entry_freq: Some(tile.freq),
        name: tile.name.clone(),
        mode: mode.clone(),
    });

    source.set_wideband_iq_enabled(true);
    let result: Result<(), String> = async {
        engine.begin_wideband_tile(center, &mode).await;
        transport.tune(center, &mode).await?;
        let settle = engine.profile().settle_ms;
        if settle > 0 {
            tokio::time::sleep(Duration::from_millis(settle)).await;
        }
        let _ = transport.drain().await;
        set_spectrum_only(engine, true, &transport);
        let direct_read = owned_view.is_none();
        scan_band_search_mode(
            engine,
            &transport,
            direct_read,
            center,
            sample_rate,
            iq_scale,
            tile,
            persistent,
            visit_seconds,
        )
        .await?;
        Ok(())
    }
    .await;
    set_spectrum_only(engine, false, &transport);
    source.set_wideband_iq_enabled(false);
    if let Some(view) = owned_view.as_ref() {
        let _ = view.close().await;
    }
    let interrupted = engine.abort_flag().await;
    guard.clear();
    if !interrupted {
        engine.set_run_state("scanning").await;
        engine.emit_state().await;
    }
    result
}

/// Scan one group of profile frequencies sharing the receiver span.
pub async fn scan_group(
    engine: &Arc<Engine>,
    group: &[ScanItem],
    center_hz: Option<u64>,
) -> Result<(), String> {
    if group.len() < 2 {
        for item in group {
            engine
                .channel(item.0, item.1.clone(), item.2.clone())
                .await?;
        }
        return Ok(());
    }
    scan_tile(
        engine,
        vec![group.to_vec()],
        center_hz,
        false,
        Some(1.5),
    )
    .await
}

/// Scan every batch of one tuning tile on a continuous wideband stream.
pub async fn scan_tile(
    engine: &Arc<Engine>,
    batches: Vec<Vec<ScanItem>>,
    center_hz: Option<u64>,
    persistent: bool,
    visit_seconds: Option<f64>,
) -> Result<(), String> {
    let flat: Vec<ScanItem> = batches.iter().flatten().cloned().collect();
    if flat.is_empty() {
        return Ok(());
    }
    let source = match wideband_source(engine) {
        Some(src) => src,
        None => {
            for item in flat {
                engine
                    .channel(item.0, item.1.clone(), item.2.clone())
                    .await?;
            }
            return Ok(());
        }
    };
    let dev = engine.device.clone();
    let mut transport: Arc<dyn SdrDevice> = dev.clone();
    let mut owned_view: Option<Arc<dyn SdrDevice>> = None;
    if let Some(entries) = dev.wideband_slot_entries() {
        let entry = entries
            .iter()
            .find(|e| e.connected && Arc::ptr_eq(&e.source, &source))
            .cloned();
        let Some(entry) = entry else {
            for item in flat {
                engine
                    .channel(item.0, item.1.clone(), item.2.clone())
                    .await?;
            }
            return Ok(());
        };
        let view = match entry
            .slot_key
            .and_then(|key| dev.wideband_slot_view(key))
        {
            Some(view) => view,
            None => {
                for item in flat {
                    engine
                        .channel(item.0, item.1.clone(), item.2.clone())
                        .await?;
                }
                return Ok(());
            }
        };
        transport = view.clone();
        owned_view = Some(view);
        transport.open().await?;
    }

    let sample_rate = wideband_span_hz(&source, engine) as u32;
    let iq_scale = source.input_iq_scale();
    let f_min = flat.iter().map(|item| item.0).min().unwrap_or(0);
    let f_max = flat.iter().map(|item| item.0).max().unwrap_or(0);
    let center = center_hz
        .unwrap_or_else(|| ((f_min as f64 + f_max as f64) / 2.0).round_ties_even() as u64);
    let main_mode = if flat[0].1.is_empty() {
        "nfm".to_string()
    } else {
        flat[0].1.clone()
    };
    let span_f = sample_rate as f64;
    // The status band covers exactly the profile frequencies scanned in this
    // tile (min..max), not the full hardware tile window.  The configured
    // `wideband_tile_percent` still decides how the profile is grouped into
    // tiles (tile_groups), so shrinking it splits the profile into smaller
    // scanned bands.
    let scanned_min = flat.iter().map(|item| item.0).min().unwrap_or(center);
    let scanned_max = flat.iter().map(|item| item.0).max().unwrap_or(center);
    let guard = ActivityGuard::new(engine);
    engine.set_scan_tile(ScanTileInfo {
        center_hz: center,
        span_hz: span_f,
        low_hz: scanned_min as f64,
        high_hz: scanned_max as f64,
        band_search: false,
        entry_freq: None,
        name: None,
        mode: main_mode.clone(),
    });

    source.set_wideband_iq_enabled(true);
    let result: Result<(), String> = async {
        engine.begin_wideband_tile(center, &main_mode).await;
        transport.tune(center, &main_mode).await?;
        let settle = engine.profile().settle_ms;
        if settle > 0 {
            tokio::time::sleep(Duration::from_millis(settle)).await;
        }
        let _ = transport.drain().await;
        set_spectrum_only(engine, true, &transport);
        let direct_read = owned_view.is_none();
        let batch_list: Vec<&Vec<ScanItem>> = batches.iter().filter(|b| !b.is_empty()).collect();
        if config::global().wideband_peak_scan() {
            scan_tile_peak_mode(
                engine,
                &transport,
                direct_read,
                center,
                sample_rate,
                iq_scale,
                &flat,
                persistent,
                visit_seconds,
            )
            .await?;
        } else {
            for batch in batch_list {
                if engine.abort_flag().await {
                    break;
                }
                let interrupted = run_channel_batch(
                    engine,
                    &transport,
                    direct_read,
                    center,
                    sample_rate,
                    iq_scale,
                    batch,
                )
                .await?;
                if interrupted {
                    break;
                }
            }
        }
        Ok(())
    }
    .await;
    set_spectrum_only(engine, false, &transport);
    source.set_wideband_iq_enabled(false);
    if let Some(view) = owned_view.as_ref() {
        let _ = view.close().await;
    }
    let interrupted = engine.abort_flag().await;
    guard.clear();
    if !interrupted {
        engine.set_run_state("scanning").await;
        engine.emit_state().await;
    }
    result
}

#[cfg(test)]
mod tests {
    use super::*;
    use crate::hub::{Client, Hub, Out};
    use crate::models::{SdrInfo, ScanEntry, ScanProfile};
    use crate::storage::Storage;
    use crate::tuners::base::now_ts;
    use rand::rngs::StdRng;
    use rand::{Rng, SeedableRng};
    use std::sync::atomic::{AtomicU64, AtomicUsize};
    use std::sync::OnceLock;

    const SR: u32 = 2_400_000;
    const SRF: f64 = 2_400_000.0;
    const BLOCK: usize = 163_200;
    const AUDIO_HZ: f64 = 1_000.0;
    const FM_DEV: f64 = 75_000.0;
    const TWO_PI: f64 = 2.0 * std::f64::consts::PI;

    static TEST_LOCK: tokio::sync::Mutex<()> = tokio::sync::Mutex::const_new(());
    static TMP_COUNTER: AtomicU64 = AtomicU64::new(0);

    fn ensure_config() {
        if !config::is_initialized() {
            let dir = std::env::temp_dir().join(format!(
                "sdrscan-rust-wideband-tests-{}",
                std::process::id()
            ));
            let _ = std::fs::create_dir_all(&dir);
            std::env::set_var("SDRSCAN_HOME", &dir);
            config::Config::init();
        }
    }

    fn reset_defaults() {
        let cfg = config::global();
        cfg.wideband_scan_channels.store(3, Ordering::Relaxed);
        cfg.wideband_scan_dwell_ms.store(120, Ordering::Relaxed);
        cfg.wideband_peak_scan.store(true, Ordering::Relaxed);
        cfg.wideband_peak_observe_ms.store(500, Ordering::Relaxed);
        cfg.wideband_nearest_peak.store(false, Ordering::Relaxed);
        cfg.noise_gate.store(true, Ordering::Relaxed);
        let def = analysis::RecordFilter::default();
        let val = serde_json::to_value(&def).unwrap();
        let _ = cfg.save_record_filter(&val);
    }

    fn temp_dir(tag: &str) -> PathBuf {
        let n = TMP_COUNTER.fetch_add(1, Ordering::Relaxed);
        let dir = std::env::temp_dir().join(format!(
            "sdrscan-wb-{}-{}-{}",
            tag,
            std::process::id(),
            n
        ));
        let _ = std::fs::create_dir_all(&dir);
        dir
    }

    async fn make_engine(device: Arc<dyn SdrDevice>, profile: ScanProfile) -> Arc<Engine> {
        let dir = temp_dir("engine");
        let storage = Arc::new(Storage::open(&dir.join("test.sqlite3"), &dir.join("audio")).unwrap());
        let hub = Arc::new(Hub::new());
        let engine = Engine::new(device, storage, hub);
        *engine.profile.write().unwrap() = profile;
        engine
    }

    fn attach_client(hub: &Arc<Hub>) -> Arc<Client> {
        let client = hub.new_client("test".into());
        hub.add(client.clone());
        client
    }

    fn drain_events(client: &Arc<Client>) -> Vec<Value> {
        let mut out = Vec::new();
        while let Some(item) = client.try_pop() {
            if let Out::Text(t) = item {
                if let Ok(v) = serde_json::from_str::<Value>(&t) {
                    out.push(v);
                }
            }
        }
        out
    }

    fn wfm_profile(squelch: f64, min_ms: u64, hang_ms: u64, max_record: u64) -> ScanProfile {
        ScanProfile {
            name: "test".into(),
            entries: Vec::new(),
            ignored_freqs: Vec::new(),
            squelch_db: squelch,
            min_signal_ms: min_ms,
            hang_ms,
            settle_ms: 0,
            measure_ms: 20,
            max_record_seconds: max_record,
        }
    }

    fn fast_normal(rng: &mut StdRng) -> f64 {
        let sum: f64 = (0..4).map(|_| rng.gen::<f64>()).sum();
        (sum - 2.0) * 3.0f64.sqrt()
    }

    /// Displayed panorama bytes for a synthetic IQ block, produced by the
    /// same device DSP the waterfall uses (`rtltcp::Dsp::spectrum`: Welch
    /// PSD -> flatten -> median -> uint8 relative-dB encoding).
    fn displayed_panorama(iq: &[Complex32], bins: usize) -> Vec<u8> {
        let mut dsp = Dsp::new(SR);
        dsp.bins = bins;
        dsp.wf_avg = 1;
        dsp.wf_flatten = true;
        dsp.spectrum(iq).0
    }

    /// Old selection score (64-segment Welch PSD, 10th-percentile corrected
    /// noise, channel-INTEGRATED power over the whole mode bandwidth). Kept
    /// in tests only, to prove that a signal whose integrated power would
    /// have passed the old filter is now rejected when its visible displayed
    /// peak does not reach the squelch line.
    fn legacy_integrated_snr_db(
        iq: &[Complex32],
        center_hz: u64,
        sample_rate: f64,
        freq_hz: u64,
        bw_hz: f64,
    ) -> f64 {
        let n_samples = iq.len();
        let target_bin = (bw_hz / 2.0).clamp(500.0, 8000.0);
        let wanted = ((sample_rate / target_bin).ceil() as usize).max(256);
        let mut nfft = 256usize;
        while nfft < wanted && nfft < 8192 {
            nfft <<= 1;
        }
        let segments = 64usize.min(n_samples / nfft);
        assert!(segments >= 1, "legacy PSD needs one full segment");
        let window: Vec<f32> = (0..nfft)
            .map(|k| {
                (0.5 - 0.5
                    * (2.0 * std::f64::consts::PI * k as f64 / (nfft - 1) as f64).cos())
                    as f32
            })
            .collect();
        let mut planner = FftPlanner::<f32>::new();
        let fft = planner.plan_fft_forward(nfft);
        let mut psd = vec![0.0f64; nfft];
        let mut buf: Vec<Complex32> = vec![Complex32::new(0.0, 0.0); nfft];
        for seg in 0..segments {
            let base = seg * nfft;
            let mut mean_re = 0.0f64;
            let mut mean_im = 0.0f64;
            for k in 0..nfft {
                mean_re += iq[base + k].re as f64;
                mean_im += iq[base + k].im as f64;
            }
            mean_re /= nfft as f64;
            mean_im /= nfft as f64;
            for k in 0..nfft {
                let re = ((iq[base + k].re as f64 - mean_re) as f32) * window[k];
                let im = ((iq[base + k].im as f64 - mean_im) as f32) * window[k];
                buf[k] = Complex32::new(re, im);
            }
            fft.process(&mut buf);
            for k in 0..nfft {
                let j = (k + nfft / 2) % nfft;
                psd[j] += (buf[k].re as f64).powi(2) + (buf[k].im as f64).powi(2);
            }
        }
        for v in psd.iter_mut() {
            *v /= segments as f64;
        }
        let p_low = analysis::percentile(&psd, 10.0);
        let df = (2.0 * segments as f64).max(2.0);
        let z_low = -1.2815515655446004f64;
        let base_q = 1.0 - 2.0 / (9.0 * df) + z_low * (2.0 / (9.0 * df)).sqrt();
        let q_low = df * base_q * base_q * base_q;
        let noise_bin = p_low * (df / q_low.max(1e-9));
        let offset = freq_hz as f64 - center_hz as f64;
        let idx = (offset / sample_rate * nfft as f64).round_ties_even() as i64
            + (nfft / 2) as i64;
        let width = ((bw_hz / sample_rate * nfft as f64).round_ties_even() as i64).max(1);
        let left = (idx - width / 2).max(0) as usize;
        let right = ((idx - width / 2 + width).max(0) as usize).min(nfft);
        let power: f64 = psd[left..right].iter().sum();
        let noise = noise_bin * (right - left).max(1) as f64;
        10.0 * ((power.max(0.0) / noise + 1e-18).log10())
    }

    struct TestChunk {
        cu8: Vec<u8>,
        noise_db: f64,
    }

    fn synthetic_chunks() -> Arc<Vec<TestChunk>> {
        static CACHE: OnceLock<Arc<Vec<TestChunk>>> = OnceLock::new();
        CACHE
            .get_or_init(|| {
                let stations = [
                    (0.0f64, 0.25f64, 0.0f64, 1.9f64),
                    (-400_000.0, 0.20, 0.4, 1.7),
                    (400_000.0, 0.22, 0.8, 2.1),
                ];
                let mut rng = StdRng::seed_from_u64(7);
                let count = (3.1 * SRF / BLOCK as f64) as usize;
                let noise_db =
                    10.0 * ((0.008f64 * 0.008 * 2.0) * (200_000.0 / SRF) + 1e-12).log10();
                let mut chunks = Vec::with_capacity(count);
                for index in 0..count {
                    let mut cu8 = Vec::with_capacity(BLOCK * 2);
                    let base = (index * BLOCK) as f64 / SRF;
                    for i in 0..BLOCK {
                        let t = base + i as f64 / SRF;
                        let mut re = 0.0f64;
                        let mut im = 0.0f64;
                        for (offset, amp, start, end) in stations {
                            if t >= start && t < end {
                                let phase = TWO_PI * offset * t
                                    + (FM_DEV / AUDIO_HZ) * (TWO_PI * AUDIO_HZ * t).sin();
                                re += amp * phase.cos();
                                im += amp * phase.sin();
                            }
                        }
                        re += 0.008 * fast_normal(&mut rng);
                        im += 0.008 * fast_normal(&mut rng);
                        cu8.push((re * 127.5 + 127.5).round().clamp(0.0, 255.0) as u8);
                        cu8.push((im * 127.5 + 127.5).round().clamp(0.0, 255.0) as u8);
                    }
                    chunks.push(TestChunk { cu8, noise_db });
                }
                Arc::new(chunks)
            })
            .clone()
    }

    struct FakeDevice {
        info: StdMutex<SdrInfo>,
        chunks: Arc<Vec<TestChunk>>,
        index: AtomicUsize,
        raw_scale: f64,
        read_delay_ms: u64,
        tune_count: AtomicUsize,
        drain_count: AtomicUsize,
    }

    impl FakeDevice {
        fn new(driver: &str, chunks: Arc<Vec<TestChunk>>, raw_scale: f64, delay_ms: u64) -> Self {
            Self {
                info: StdMutex::new(SdrInfo {
                    id: "fake-rtl".into(),
                    name: "Fake SDR".into(),
                    driver: driver.into(),
                    min_freq: 24_000_000,
                    max_freq: 1_700_000_000,
                    sample_rate: SR as u64,
                    connected: true,
                    tuner: driver.into(),
                    max_sample_rate: SR as u64,
                    gain_db: None,
                }),
                chunks,
                index: AtomicUsize::new(0),
                raw_scale,
                read_delay_ms: delay_ms,
                tune_count: AtomicUsize::new(0),
                drain_count: AtomicUsize::new(0),
            }
        }
    }

    #[async_trait::async_trait]
    impl SdrDevice for FakeDevice {
        fn info(&self) -> SdrInfo {
            self.info.lock().unwrap().clone()
        }
        fn input_iq_scale(&self) -> f64 {
            if self.raw_scale > 0.0 {
                self.raw_scale
            } else {
                1.0
            }
        }
        async fn open(&self) -> Result<(), String> {
            Ok(())
        }
        async fn close(&self) -> Result<(), String> {
            Ok(())
        }
        async fn tune(&self, _freq: u64, _mode: &str) -> Result<(), String> {
            self.tune_count.fetch_add(1, Ordering::Relaxed);
            Ok(())
        }
        async fn read(&self) -> Result<AudioChunk, String> {
            if self.read_delay_ms > 0 {
                tokio::time::sleep(Duration::from_millis(self.read_delay_ms)).await;
            }
            let idx = self.index.fetch_add(1, Ordering::Relaxed);
            let Some(chunk) = self.chunks.get(idx) else {
                return Ok(AudioChunk {
                    pcm: Vec::new(),
                    rssi: -120.0,
                    ts: now_ts(),
                    iq_cu8: Some(Vec::new()),
                    ..Default::default()
                });
            };
            // The displayed panorama is computed from the same normalized IQ
            // block (exactly like the device DSP), so spectral selection sees
            // the same relative-dB peak heights the waterfall shows.
            let normalized = parse_cu8_iq(&chunk.cu8);
            let spectrum = displayed_panorama(&normalized, 1024);
            if self.raw_scale > 0.0 {
                let mut iq = normalized;
                for c in iq.iter_mut() {
                    c.re *= self.raw_scale as f32;
                    c.im *= self.raw_scale as f32;
                }
                Ok(AudioChunk {
                    pcm: Vec::new(),
                    rssi: -50.0,
                    ts: now_ts(),
                    spectrum: Some(spectrum),
                    spectrum_bins: 1024,
                    spectrum_span_hz: SRF,
                    noise_db: Some(chunk.noise_db),
                    raw_iq: Some(Arc::new(iq)),
                    raw_iq_scale: self.raw_scale,
                    ..Default::default()
                })
            } else {
                Ok(AudioChunk {
                    pcm: Vec::new(),
                    rssi: -50.0,
                    ts: now_ts(),
                    spectrum: Some(spectrum),
                    spectrum_bins: 1024,
                    spectrum_span_hz: SRF,
                    noise_db: Some(chunk.noise_db),
                    iq_cu8: Some(chunk.cu8.clone()),
                    ..Default::default()
                })
            }
        }
        async fn drain(&self) -> Result<usize, String> {
            self.drain_count.fetch_add(1, Ordering::Relaxed);
            Ok(0)
        }
    }

    fn continuous_chunk(index: u64, rng: &mut StdRng) -> AudioChunk {
        let start = index as f64 * BLOCK as f64 / SRF;
        let mut iq = Vec::with_capacity(BLOCK);
        let stations = [(100_000.0f64, 0.25f64), (-100_000.0, 0.22)];
        for i in 0..BLOCK {
            let t = start + i as f64 / SRF;
            let mut re = 0.0f64;
            let mut im = 0.0f64;
            for (offset, amp) in stations {
                let phase = TWO_PI * offset * t
                    + (FM_DEV / AUDIO_HZ) * (TWO_PI * AUDIO_HZ * t).sin();
                re += amp * phase.cos();
                im += amp * phase.sin();
            }
            re += 0.008 * fast_normal(rng);
            im += 0.008 * fast_normal(rng);
            iq.push(Complex32::new(re as f32, im as f32));
        }
        let noise_db = 10.0 * ((0.008f64 * 0.008 * 2.0) * (200_000.0 / SRF) + 1e-12).log10();
        let spectrum = displayed_panorama(&iq, 1024);
        AudioChunk {
            pcm: Vec::new(),
            rssi: -50.0,
            ts: now_ts(),
            spectrum: Some(spectrum),
            spectrum_bins: 1024,
            spectrum_span_hz: SRF,
            noise_db: Some(noise_db),
            raw_iq: Some(Arc::new(iq)),
            raw_iq_scale: 1.0,
            ..Default::default()
        }
    }

    struct ContinuousFakeDevice {
        info: StdMutex<SdrInfo>,
        index: AtomicU64,
        rng: StdMutex<StdRng>,
        read_delay_ms: u64,
        tune_count: AtomicUsize,
        drain_count: AtomicUsize,
    }

    impl ContinuousFakeDevice {
        fn new(driver: &str, delay_ms: u64) -> Self {
            Self {
                info: StdMutex::new(SdrInfo {
                    id: "fake-rtl".into(),
                    name: "Fake SDR".into(),
                    driver: driver.into(),
                    min_freq: 24_000_000,
                    max_freq: 1_700_000_000,
                    sample_rate: SR as u64,
                    connected: true,
                    tuner: driver.into(),
                    max_sample_rate: SR as u64,
                    gain_db: None,
                }),
                index: AtomicU64::new(0),
                rng: StdMutex::new(StdRng::seed_from_u64(9)),
                read_delay_ms: delay_ms,
                tune_count: AtomicUsize::new(0),
                drain_count: AtomicUsize::new(0),
            }
        }
        fn reads(&self) -> u64 {
            self.index.load(Ordering::Relaxed)
        }
    }

    #[async_trait::async_trait]
    impl SdrDevice for ContinuousFakeDevice {
        fn info(&self) -> SdrInfo {
            self.info.lock().unwrap().clone()
        }
        async fn open(&self) -> Result<(), String> {
            Ok(())
        }
        async fn close(&self) -> Result<(), String> {
            Ok(())
        }
        async fn tune(&self, _freq: u64, _mode: &str) -> Result<(), String> {
            self.tune_count.fetch_add(1, Ordering::Relaxed);
            Ok(())
        }
        async fn read(&self) -> Result<AudioChunk, String> {
            if self.read_delay_ms > 0 {
                tokio::time::sleep(Duration::from_millis(self.read_delay_ms)).await;
            }
            let index = self.index.fetch_add(1, Ordering::Relaxed);
            let mut rng = self.rng.lock().unwrap_or_else(|e| e.into_inner());
            Ok(continuous_chunk(index, &mut rng))
        }
        async fn drain(&self) -> Result<usize, String> {
            self.drain_count.fetch_add(1, Ordering::Relaxed);
            Ok(0)
        }
    }

    struct LateSignalFakeDevice {
        info: StdMutex<SdrInfo>,
        index: AtomicU64,
        rng: StdMutex<StdRng>,
        read_delay_ms: u64,
        late_after: f64,
    }

    impl LateSignalFakeDevice {
        fn new(late_after: f64, delay_ms: u64) -> Self {
            Self {
                info: StdMutex::new(SdrInfo {
                    id: "fake-rtl".into(),
                    name: "Fake SDR".into(),
                    driver: "rtltcp".into(),
                    min_freq: 24_000_000,
                    max_freq: 1_700_000_000,
                    sample_rate: SR as u64,
                    connected: true,
                    tuner: "rtltcp".into(),
                    max_sample_rate: SR as u64,
                    gain_db: None,
                }),
                index: AtomicU64::new(0),
                rng: StdMutex::new(StdRng::seed_from_u64(9)),
                read_delay_ms: delay_ms,
                late_after,
            }
        }
        fn reads(&self) -> u64 {
            self.index.load(Ordering::Relaxed)
        }
    }

    #[async_trait::async_trait]
    impl SdrDevice for LateSignalFakeDevice {
        fn info(&self) -> SdrInfo {
            self.info.lock().unwrap().clone()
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
            if self.read_delay_ms > 0 {
                tokio::time::sleep(Duration::from_millis(self.read_delay_ms)).await;
            }
            let index = self.index.fetch_add(1, Ordering::Relaxed);
            let start = index as f64 * BLOCK as f64 / SRF;
            let mut rng = self.rng.lock().unwrap_or_else(|e| e.into_inner());
            let mut iq = Vec::with_capacity(BLOCK);
            for i in 0..BLOCK {
                let t = start + i as f64 / SRF;
                let mut re = 0.0f64;
                let mut im = 0.0f64;
                let phase_a = (FM_DEV / AUDIO_HZ) * (TWO_PI * AUDIO_HZ * t).sin();
                re += 0.25 * phase_a.cos();
                im += 0.25 * phase_a.sin();
                if t >= self.late_after {
                    let phase_b = TWO_PI * 200_000.0 * t
                        + (FM_DEV / 1_300.0) * (TWO_PI * 1_300.0 * t).sin();
                    re += 0.25 * phase_b.cos();
                    im += 0.25 * phase_b.sin();
                }
                re += 0.008 * fast_normal(&mut rng);
                im += 0.008 * fast_normal(&mut rng);
                iq.push(Complex32::new(re as f32, im as f32));
            }
            let noise_db = 10.0 * ((0.008f64 * 0.008 * 2.0) * (200_000.0 / SRF) + 1e-12).log10();
            let spectrum = displayed_panorama(&iq, 1024);
            Ok(AudioChunk {
                pcm: Vec::new(),
                rssi: -50.0,
                ts: now_ts(),
                spectrum: Some(spectrum),
                spectrum_bins: 1024,
                spectrum_span_hz: SRF,
                noise_db: Some(noise_db),
                raw_iq: Some(Arc::new(iq)),
                raw_iq_scale: 1.0,
                ..Default::default()
            })
        }
    }

    fn item(freq: u64, mode: &str, name: Option<&str>) -> ScanItem {
        (freq, mode.to_string(), name.map(|s| s.to_string()))
    }

    #[test]
    fn groups_close_frequencies_and_honours_limit() {
        let plan = vec![
            item(102_500_000, "wfm", Some("a")),
            item(102_100_000, "wfm", Some("b")),
            item(102_900_000, "wfm", Some("c")),
            item(130_000_000, "wfm", Some("d")),
        ];
        let groups = group_plan(&plan, 3, 2_400_000);
        assert_eq!(groups.len(), 2);
        assert_eq!(
            groups[0].iter().map(|i| i.0).collect::<Vec<_>>(),
            vec![102_500_000, 102_100_000, 102_900_000]
        );
        assert_eq!(groups[1].iter().map(|i| i.0).collect::<Vec<_>>(), vec![130_000_000]);
    }

    #[test]
    fn service_groups_respect_limit_and_digital_single() {
        let plan = vec![
            item(145_000_000, "dmr", Some("digital")),
            item(145_100_000, "nfm", Some("voice")),
        ];
        let groups = group_plan(&plan, 3, 2_400_000);
        assert_eq!(groups.len(), 2);
        assert_eq!(groups[0], vec![plan[0].clone()]);
        assert_eq!(groups[1], vec![plan[1].clone()]);

        // 5 frequencies limited to 3 channels -> 2 batches on same centre.
        let plan: Vec<ScanItem> = (0..5)
            .map(|i| item(100_000_000 + i * 100_000, "wfm", None))
            .collect();
        let groups = tile_groups(&plan, 3, 2_400_000);
        assert_eq!(groups.len(), 2);
        assert_eq!(groups[0].items.len(), 3);
        assert_eq!(groups[1].items.len(), 2);
        assert_eq!(groups[0].center_hz, groups[1].center_hz);
    }

    #[test]
    fn peak_ranking_strongest_first() {
        let scored = vec![
            (9.0, item(100_000_000, "nfm", None)),
            (18.0, item(100_005_000, "nfm", None)),
            (7.0, item(100_100_000, "nfm", None)),
            (12.0, item(100_105_000, "nfm", None)),
        ];
        let mut bw = HashMap::new();
        bw.insert("nfm".to_string(), 12_500.0);
        let ranked = rank_peak_candidates(&scored, &bw);
        assert_eq!(
            ranked.iter().map(|(_, it)| it.0).collect::<Vec<_>>(),
            vec![100_005_000, 100_105_000]
        );
        assert_eq!(ranked.iter().map(|(s, _)| *s).collect::<Vec<_>>(), vec![18.0, 12.0]);
        assert_eq!(
            pick_peak_candidates(&scored, &bw)
                .iter()
                .map(|it| it.0)
                .collect::<Vec<_>>(),
            vec![100_005_000, 100_105_000]
        );
    }

    #[test]
    fn wfm_guard_blocks_edge_duplicates_and_keeps_narrow_spacing() {
        let wfm = channel_guard_hz(200_000.0);
        assert!(wfm > 112_500.0, "±112.5 kHz duplicate points must merge: {wfm}");
        assert!(wfm < 200_000.0, "two stations 200 kHz apart stay separate: {wfm}");
        let nfm = channel_guard_hz(12_500.0);
        assert!(nfm > 0.0 && nfm < 12_500.0, "adjacent 12.5 kHz NFM stays valid: {nfm}");
    }

    #[test]
    fn late_candidates_do_not_fit_a_time_limited_tile_visit() {
        assert!(recording_fits_visit(0.5, 1.0, 35.0, 0.82, 30.0));
        assert!(!recording_fits_visit(6.0, 1.0, 35.0, 0.82, 30.0));
        // Infinite visit (persistent tile) is handled by the caller, but the
        // helper still reports whether the remaining budget covers a clip.
        assert!(!recording_fits_visit(1.0, 5.0, 0.0, 0.3, 30.0));
    }

    #[test]
    fn tile_busy_extension_covers_max_record_seconds() {
        assert!(tile_busy_extra_for(30, 300) >= 35.0);
        assert!(tile_busy_extra_for(0, 300) >= 305.0);
        assert!(tile_busy_extra_for(0, 0) >= 305.0);
        assert!(tile_busy_extra_for(5, 300) >= 20.0);
    }

    #[test]
    fn fifty_mhz_tiles_keep_channels_close_to_center() {
        let plan: Vec<ScanItem> = (88_000_000..=150_000_000u64)
            .step_by(12_500)
            .map(|f| item(f, "wfm", None))
            .collect();
        let groups = tile_groups(&plan, 10, 50_000_000);
        let centers: HashSet<u64> = groups.iter().map(|g| g.center_hz).collect();
        assert_eq!(centers.len(), 4);
        for group in &groups {
            for it in &group.items {
                let dist = (it.0 as i64 - group.center_hz as i64).abs();
                assert!(dist <= 8_400_000, "{} too far from tile {}", it.0, group.center_hz);
            }
        }
        let tile_904: Vec<u64> = groups
            .iter()
            .filter(|g| g.items.iter().any(|it| it.0 == 90_400_000))
            .map(|g| g.center_hz)
            .collect();
        assert_eq!(tile_904.len(), 1);
        assert!((90_400_000i64 - tile_904[0] as i64).abs() <= 6_100_000);

        let plan120: Vec<ScanItem> = (120_000_000..=150_000_000u64)
            .step_by(12_500)
            .map(|f| item(f, "nfm", None))
            .collect();
        let groups120 = tile_groups(&plan120, 10, 50_000_000);
        let centers120: HashSet<u64> = groups120.iter().map(|g| g.center_hz).collect();
        assert_eq!(centers120.len(), 2);
        let tile_146: Vec<u64> = groups120
            .iter()
            .filter(|g| g.items.iter().any(|it| it.0 == 146_250_000))
            .map(|g| g.center_hz)
            .collect();
        assert!((146_250_000i64 - tile_146[0] as i64).abs() <= 3_000_000);
    }

    #[test]
    fn span_split_and_interspersed_far_entries() {
        let plan = vec![
            item(100_000_000, "nfm", Some("a")),
            item(102_500_000, "nfm", Some("b")),
            item(102_600_000, "nfm", Some("c")),
        ];
        let groups = group_plan(&plan, 3, 2_400_000);
        assert_eq!(
            groups.iter().map(|g| g.iter().map(|i| i.0).collect::<Vec<_>>()).collect::<Vec<_>>(),
            vec![vec![100_000_000], vec![102_500_000, 102_600_000]]
        );
        let plan = vec![
            item(102_500_000, "nfm", Some("a")),
            item(130_000_000, "nfm", Some("far")),
            item(102_100_000, "nfm", Some("b")),
            item(102_900_000, "nfm", Some("c")),
        ];
        let groups = group_plan(&plan, 3, 2_400_000);
        assert_eq!(groups.len(), 2);
        let mut g0: Vec<u64> = groups[0].iter().map(|i| i.0).collect();
        g0.sort();
        assert_eq!(g0, vec![102_100_000, 102_500_000, 102_900_000]);
        assert_eq!(groups[1][0].0, 130_000_000);
    }

    #[test]
    fn plan_slot_shards_preserves_frequencies_and_groups() {
        let mut plan: Vec<ScanItem> = (0..8)
            .map(|i| item(100_000_000 + i * 100_000, "wfm", Some(&format!("a{i}"))))
            .collect();
        plan.extend(
            (0..4)
                .map(|i| item(500_000_000 + i * 100_000, "wfm", Some(&format!("b{i}")))),
        );
        let spans = vec![50_000_000u64, 10_000_000, 8_000_000];
        let shards = plan_slot_shards(&plan, &spans, 3);
        assert_eq!(shards.len(), 3);
        let mut got: Vec<u64> = shards.iter().flatten().map(|i| i.0).collect();
        let mut want: Vec<u64> = plan.iter().map(|i| i.0).collect();
        got.sort();
        want.sort();
        assert_eq!(got, want);
        let groups = group_plan(&plan, 3, 50_000_000);
        let shard_sets: Vec<HashSet<u64>> = shards
            .iter()
            .map(|s| s.iter().map(|i| i.0).collect())
            .collect();
        for group in &groups {
            let gset: HashSet<u64> = group.iter().map(|i| i.0).collect();
            let owners = shard_sets
                .iter()
                .filter(|sset| gset.is_subset(sset))
                .count();
            assert_eq!(owners, 1);
        }
        assert!(!shards[0].is_empty());
    }

    #[test]
    fn wideband_source_only_accepts_wideband_drivers() {
        for driver in ["rtltcp", "fobos", "hackrf", "sdrplay", "rtlsdr", "mock", "b200"] {
            let dev: Arc<dyn SdrDevice> =
                Arc::new(FakeDevice::new(driver, Arc::new(Vec::new()), 0.0, 0));
            let slots = wideband_slots(&dev);
            assert_eq!(slots.len(), 1, "driver {driver} should be accepted");
        }
    }

    #[tokio::test]
    async fn three_fm_signals_recorded_and_noise_rejected() {
        let _guard = TEST_LOCK.lock().await;
        ensure_config();
        reset_defaults();
        let cfg = config::global();
        cfg.wideband_peak_scan.store(false, Ordering::Relaxed);
        cfg.wideband_scan_dwell_ms.store(250, Ordering::Relaxed);

        let chunks = synthetic_chunks();
        let device = Arc::new(FakeDevice::new("rtltcp", chunks, 0.0, 25));
        let engine = make_engine(device, wfm_profile(8.5, 100, 300, 10)).await;
        let client = attach_client(&engine.hub);
        let group = vec![
            item(102_500_000, "wfm", Some("A")),
            item(102_100_000, "wfm", Some("B")),
            item(102_900_000, "wfm", Some("C")),
            item(102_300_000, "wfm", Some("NOISE")),
        ];
        let groups = group_plan(&group, 4, SR as u64);
        assert_eq!(groups.len(), 1);
        let result = tokio::time::timeout(
            Duration::from_secs(20),
            scan_group(&engine, &groups[0], None),
        )
        .await
        .expect("wideband scan timed out");
        result.unwrap();

        let events = drain_events(&client);
        let mut started = HashSet::new();
        let mut ended = HashSet::new();
        let mut start_events = Vec::new();
        for ev in &events {
            match ev.get("type").and_then(|v| v.as_str()) {
                Some("signal_start") => {
                    let rec = ev.get("recording").cloned().unwrap_or(Value::Null);
                    started.insert(rec.get("freq").and_then(|v| v.as_u64()).unwrap_or(0));
                    start_events.push(rec);
                }
                Some("signal_end") => {
                    let rec = ev.get("recording").cloned().unwrap_or(Value::Null);
                    ended.insert(rec.get("freq").and_then(|v| v.as_u64()).unwrap_or(0));
                }
                _ => {}
            }
        }
        let want: HashSet<u64> = [102_100_000, 102_500_000, 102_900_000].into_iter().collect();
        assert_eq!(started, want);
        assert_eq!(ended, want);
        assert!(start_events
            .iter()
            .all(|rec| rec.get("wideband").and_then(|v| v.as_bool()) == Some(true)));
        let records = engine.storage.list(None, 100);
        let rec_freqs: HashSet<u64> = records.iter().map(|r| r.freq).collect();
        assert_eq!(rec_freqs, want);
        assert_eq!(records.len(), 3);
        for rec in &records {
            assert!(rec.wideband);
            let path = std::path::Path::new(&rec.path);
            assert!(path.exists(), "missing {}", rec.path);
            assert!(std::fs::metadata(path).unwrap().len() > 10_000);
        }
        assert!(events.iter().all(|ev| ev
            .get("recording")
            .and_then(|r| r.get("freq"))
            .and_then(|v| v.as_u64())
            != Some(102_300_000)));
        let persisted = engine.storage.get(&records[0].id).unwrap();
        assert!(persisted.wideband);
        reset_defaults();
    }

    #[tokio::test]
    async fn fobos_raw_iq_path_records_wideband_channels() {
        let _guard = TEST_LOCK.lock().await;
        ensure_config();
        reset_defaults();
        let cfg = config::global();
        cfg.wideband_peak_scan.store(false, Ordering::Relaxed);
        cfg.wideband_scan_dwell_ms.store(300, Ordering::Relaxed);
        let chunks = synthetic_chunks();
        let device = Arc::new(FakeDevice::new("fobos", chunks, 8192.0, 25));
        let engine = make_engine(device, wfm_profile(8.5, 100, 300, 10)).await;
        let group = vec![
            item(102_500_000, "wfm", Some("A")),
            item(102_100_000, "wfm", Some("B")),
            item(102_900_000, "wfm", Some("C")),
            item(102_300_000, "wfm", Some("NOISE")),
        ];
        let groups = group_plan(&group, 4, SR as u64);
        let result = tokio::time::timeout(
            Duration::from_secs(20),
            scan_group(&engine, &groups[0], None),
        )
        .await
        .expect("wideband fobos scan timed out");
        result.unwrap();
        let records = engine.storage.list(None, 100);
        let want: HashSet<u64> = [102_100_000, 102_500_000, 102_900_000].into_iter().collect();
        assert_eq!(records.iter().map(|r| r.freq).collect::<HashSet<_>>(), want);
        assert_eq!(records.len(), 3);
        reset_defaults();
    }

    async fn wait_reads(dev: &(impl ReadsCount + ?Sized), target: u64) {
        for _ in 0..2000 {
            if dev.reads() >= target {
                return;
            }
            tokio::time::sleep(Duration::from_millis(5)).await;
        }
        panic!("device did not reach read {target}");
    }

    trait ReadsCount {
        fn reads(&self) -> u64;
    }
    impl ReadsCount for ContinuousFakeDevice {
        fn reads(&self) -> u64 {
            self.reads()
        }
    }
    impl ReadsCount for LateSignalFakeDevice {
        fn reads(&self) -> u64 {
            self.reads()
        }
    }

    #[tokio::test]
    async fn always_on_station_does_not_hold_batch_forever() {
        let _guard = TEST_LOCK.lock().await;
        ensure_config();
        reset_defaults();
        let cfg = config::global();
        cfg.wideband_peak_scan.store(false, Ordering::Relaxed);
        cfg.wideband_scan_dwell_ms.store(50, Ordering::Relaxed);
        let device = Arc::new(ContinuousFakeDevice::new("rtltcp", 20));
        let engine = make_engine(device.clone(), wfm_profile(8.5, 100, 300, 1)).await;
        let group = vec![
            item(102_400_000, "wfm", Some("A")),
            item(102_600_000, "wfm", Some("B")),
        ];
        let result = tokio::time::timeout(
            Duration::from_secs(15),
            scan_group(&engine, &group, Some(102_500_000)),
        )
        .await
        .expect("always-on wideband scan timed out");
        result.unwrap();
        let mut freqs: Vec<u64> = engine.storage.list(None, 100).iter().map(|r| r.freq).collect();
        freqs.sort();
        assert_eq!(freqs, vec![102_400_000, 102_600_000]);
        assert_eq!(engine.storage.count(), 2);
        reset_defaults();
    }

    #[tokio::test]
    async fn scan_tile_batches_share_one_tune_and_stream() {
        let _guard = TEST_LOCK.lock().await;
        ensure_config();
        reset_defaults();
        let cfg = config::global();
        cfg.wideband_peak_scan.store(true, Ordering::Relaxed);
        cfg.wideband_scan_dwell_ms.store(50, Ordering::Relaxed);
        cfg.wideband_scan_channels.store(4, Ordering::Relaxed);
        cfg.wideband_peak_observe_ms.store(200, Ordering::Relaxed);
        let device = Arc::new(ContinuousFakeDevice::new("rtltcp", 20));
        let engine = make_engine(device.clone(), wfm_profile(8.5, 100, 300, 1)).await;
        let batches = vec![
            vec![item(102_000_000, "wfm", Some("NOISE-LOW"))],
            vec![item(102_400_000, "wfm", Some("A"))],
            vec![item(102_600_000, "wfm", Some("B"))],
            vec![item(102_800_000, "wfm", Some("NOISE-HIGH"))],
        ];
        let result = tokio::time::timeout(
            Duration::from_secs(15),
            scan_tile(&engine, batches, Some(102_500_000), false, Some(1.5)),
        )
        .await
        .expect("peak wideband scan timed out");
        result.unwrap();
        assert_eq!(device.tune_count.load(Ordering::Relaxed), 1);
        assert_eq!(device.drain_count.load(Ordering::Relaxed), 1);
        let mut freqs: Vec<u64> = engine.storage.list(None, 100).iter().map(|r| r.freq).collect();
        freqs.sort();
        assert_eq!(freqs, vec![102_400_000, 102_600_000]);
        reset_defaults();
    }

    #[tokio::test]
    async fn peak_pipeline_scans_new_signal_while_recording() {
        let _guard = TEST_LOCK.lock().await;
        ensure_config();
        reset_defaults();
        let cfg = config::global();
        cfg.wideband_peak_scan.store(true, Ordering::Relaxed);
        cfg.wideband_scan_dwell_ms.store(50, Ordering::Relaxed);
        cfg.wideband_scan_channels.store(2, Ordering::Relaxed);
        cfg.wideband_peak_observe_ms.store(200, Ordering::Relaxed);
        let device = Arc::new(LateSignalFakeDevice::new(1.8, 20));
        let engine = make_engine(device.clone(), wfm_profile(8.5, 100, 300, 10)).await;
        let plan = vec![vec![
            item(102_500_000, "wfm", Some("A")),
            item(102_700_000, "wfm", Some("B")),
        ]];
        let eng = engine.clone();
        let task = tokio::spawn(async move {
            scan_tile(&eng, plan, Some(102_500_000), false, Some(1.0)).await
        });
        wait_reads(device.as_ref(), 60).await;
        assert!(!task.is_finished(), "tile visit should extend while recording");
        engine.stop().await;
        let joined = tokio::time::timeout(Duration::from_secs(5), task)
            .await
            .expect("task did not stop")
            .expect("join failed");
        joined.unwrap();
        let mut freqs: Vec<u64> = engine.storage.list(None, 100).iter().map(|r| r.freq).collect();
        freqs.sort();
        freqs.dedup();
        assert_eq!(freqs, vec![102_500_000, 102_700_000]);
        reset_defaults();
    }

    #[tokio::test]
    async fn visit_extends_while_recording_for_one_continuous_clip() {
        let _guard = TEST_LOCK.lock().await;
        ensure_config();
        reset_defaults();
        let cfg = config::global();
        cfg.wideband_peak_scan.store(true, Ordering::Relaxed);
        cfg.wideband_scan_dwell_ms.store(50, Ordering::Relaxed);
        cfg.wideband_scan_channels.store(2, Ordering::Relaxed);
        cfg.wideband_peak_observe_ms.store(200, Ordering::Relaxed);
        let device = Arc::new(ContinuousFakeDevice::new("rtltcp", 20));
        let engine = make_engine(device.clone(), wfm_profile(8.5, 100, 300, 10)).await;
        let plan = vec![vec![
            item(102_400_000, "wfm", Some("A")),
            item(102_600_000, "wfm", Some("B")),
        ]];
        let eng = engine.clone();
        let task = tokio::spawn(async move {
            scan_tile(&eng, plan, Some(102_500_000), false, Some(0.8)).await
        });
        wait_reads(device.as_ref(), 48).await;
        assert!(!task.is_finished());
        assert_eq!(engine.storage.count(), 0);
        engine.stop().await;
        let joined = tokio::time::timeout(Duration::from_secs(5), task)
            .await
            .expect("task did not stop")
            .expect("join failed");
        joined.unwrap();
        let records = engine.storage.list(None, 100);
        let mut freqs: Vec<u64> = records.iter().map(|r| r.freq).collect();
        freqs.sort();
        assert_eq!(freqs, vec![102_400_000, 102_600_000]);
        for rec in &records {
            assert!(rec.duration_ms > 1200, "duration {}", rec.duration_ms);
        }
        reset_defaults();
    }

    #[tokio::test]
    async fn persistent_peak_pipeline_stops_and_saves() {
        let _guard = TEST_LOCK.lock().await;
        ensure_config();
        reset_defaults();
        let cfg = config::global();
        cfg.wideband_peak_scan.store(true, Ordering::Relaxed);
        cfg.wideband_scan_dwell_ms.store(50, Ordering::Relaxed);
        cfg.wideband_scan_channels.store(2, Ordering::Relaxed);
        cfg.wideband_peak_observe_ms.store(200, Ordering::Relaxed);
        let device = Arc::new(ContinuousFakeDevice::new("rtltcp", 20));
        let engine = make_engine(device.clone(), wfm_profile(8.5, 100, 300, 10)).await;
        let plan = vec![vec![
            item(102_400_000, "wfm", Some("A")),
            item(102_600_000, "wfm", Some("B")),
        ]];
        let eng = engine.clone();
        let task = tokio::spawn(async move {
            scan_tile(&eng, plan, Some(102_500_000), true, None).await
        });
        wait_reads(device.as_ref(), 38).await;
        assert!(!task.is_finished());
        engine.stop().await;
        let joined = tokio::time::timeout(Duration::from_secs(5), task)
            .await
            .expect("task did not stop")
            .expect("join failed");
        joined.unwrap();
        let mut freqs: Vec<u64> = engine.storage.list(None, 100).iter().map(|r| r.freq).collect();
        freqs.sort();
        freqs.dedup();
        assert_eq!(freqs, vec![102_400_000, 102_600_000]);
        reset_defaults();
    }

    #[tokio::test]
    async fn static_burst_candidate_rejected_under_strict_filter() {
        let _guard = TEST_LOCK.lock().await;
        ensure_config();
        reset_defaults();
        let strict = analysis::builtin_record_filters()
            .get("strict")
            .cloned()
            .unwrap();
        config::global().save_record_filter(&strict).unwrap();
        let device = Arc::new(FakeDevice::new("rtltcp", Arc::new(Vec::new()), 0.0, 0));
        let engine = make_engine(device, wfm_profile(6.0, 100, 300, 2)).await;
        let client = attach_client(&engine.hub);
        let rng = &mut StdRng::seed_from_u64(41);
        let quiet_n = (16_000.0 * 0.4) as usize;
        let loud_n = (16_000.0 * 2.0) as usize;
        let mut pcm = Vec::with_capacity((quiet_n + loud_n) * 2);
        for _ in 0..quiet_n {
            let v = (fast_normal(rng) * 100.0).round().clamp(-32768.0, 32767.0) as i16;
            pcm.extend_from_slice(&v.to_le_bytes());
        }
        for _ in 0..loud_n {
            let v = (fast_normal(rng) * 6000.0).round().clamp(-32768.0, 32767.0) as i16;
            pcm.extend_from_slice(&v.to_le_bytes());
        }
        let main = AudioChunk {
            pcm: Vec::new(),
            rssi: -50.0,
            ts: now_ts(),
            noise_db: Some(-80.0),
            ..Default::default()
        };
        let mut channel = WidebandChannel::new(
            engine.clone(),
            145_375_000,
            "nfm".into(),
            Some("radio".into()),
            145_000_000,
            SR,
            1.0,
        )
        .await;
        let start = Instant::now();
        let mut offset = 0usize;
        while offset < pcm.len() {
            let end = (offset + 420).min(pcm.len());
            let elapsed = (offset / 2) as f64 / 16000.0;
            let result = AudioChunk {
                pcm: pcm[offset..end].to_vec(),
                rssi: -40.0,
                ts: now_ts(),
                ..Default::default()
            };
            channel
                .process(&main, &result, start + Duration::from_secs_f64(elapsed))
                .await
                .unwrap();
            offset = end;
        }
        assert_eq!(channel.state, "idle");
        assert!(channel.visit_done);
        let events = drain_events(&client);
        assert!(events.is_empty(), "unexpected events: {:?}", events);
        assert_eq!(engine.storage.count(), 0);
        reset_defaults();
    }

    fn shaped_noise(rng: &mut StdRng, n: usize, scale: f64) -> Vec<f64> {
        let white: Vec<f64> = (0..n).map(|_| fast_normal(rng)).collect();
        let mut out = vec![0.0f64; n];
        for i in 0..n {
            let mut s = 0.0f64;
            for k in 0..4usize {
                let idx = i as i64 + k as i64 - 1;
                if idx >= 0 && (idx as usize) < n {
                    s += white[idx as usize];
                }
            }
            out[i] = s / 4.0;
        }
        let mean = out.iter().sum::<f64>() / n as f64;
        for v in out.iter_mut() {
            *v -= mean;
        }
        let var = out.iter().map(|v| v * v).sum::<f64>() / n as f64;
        let std = var.sqrt().max(1e-9);
        for v in out.iter_mut() {
            *v = *v / std * scale;
        }
        out
    }

    fn modulated_chunks() -> Arc<Vec<TestChunk>> {
        static CACHE: OnceLock<Arc<Vec<TestChunk>>> = OnceLock::new();
        CACHE
            .get_or_init(|| {
                let mut rng = StdRng::seed_from_u64(23);
                let count = (3.1 * SRF / BLOCK as f64) as usize;
                let dur = (count * BLOCK) as f64 / SRF + 1.0 / SRF;
                let n16 = (dur * 16_000.0).round() as usize;
                let t16: Vec<f64> = (0..n16).map(|i| i as f64 / 16_000.0).collect();
                let mut spur: Vec<f64> = t16
                    .iter()
                    .map(|t| {
                        0.65 * 2.0f64.sqrt() * 6000.0 * (TWO_PI * 616.4 * t).sin()
                    })
                    .collect();
                let spur_noise = shaped_noise(&mut rng, n16, 6000.0 * (1.0f64 - 0.65 * 0.65).sqrt());
                for i in 0..n16 {
                    spur[i] += spur_noise[i];
                }
                let talk_noise = shaped_noise(&mut rng, n16, 5000.0);
                let mut talk = vec![0.0f64; n16];
                for i in 0..n16 {
                    let env = (0.5 + 0.5 * (TWO_PI * 4.0 * t16[i]).sin() + 0.5).powi(2);
                    talk[i] = talk_noise[i] * env;
                }
                let weak_static = shaped_noise(&mut rng, n16, 4200.0);
                let weak_faint = shaped_noise(&mut rng, n16, 6000.0);
                let mut weak = vec![0.0f64; n16];
                for i in 0..n16 {
                    let syllables = (TWO_PI * 3.4 * t16[i]).sin().clamp(0.0, 1.0).powf(1.5);
                    weak[i] = weak_static[i] + weak_faint[i] * (0.25 + 0.75 * syllables);
                }
                let audio16 = [
                    (0.0f64, weak),
                    (-300_000.0f64, spur),
                    (300_000.0f64, talk),
                ];
                let k = TWO_PI * (FM_DEV / (SRF * 32768.0));
                let mut cum = [0.0f64; 3];
                let noise_db =
                    10.0 * ((0.008f64 * 0.008 * 2.0) * (200_000.0 / SRF) + 1e-12).log10();
                let mut chunks = Vec::with_capacity(count);
                for index in 0..count {
                    let mut cu8 = Vec::with_capacity(BLOCK * 2);
                    let base_sample = index * BLOCK;
                    for i in 0..BLOCK {
                        let n = base_sample + i;
                        let t = n as f64 / SRF;
                        let mut re = 0.0f64;
                        let mut im = 0.0f64;
                        for (ch, (offset, audio16_ch)) in audio16.iter().enumerate() {
                            let pos = t * 16_000.0;
                            let lo = (pos.floor() as usize).min(n16 - 1);
                            let hi = (lo + 1).min(n16 - 1);
                            let frac = pos - lo as f64;
                            let audio = audio16_ch[lo] * (1.0 - frac) + audio16_ch[hi] * frac;
                            cum[ch] += k * audio;
                            let phase = TWO_PI * offset * t + cum[ch];
                            re += 0.22 * phase.cos();
                            im += 0.22 * phase.sin();
                        }
                        re += 0.008 * fast_normal(&mut rng);
                        im += 0.008 * fast_normal(&mut rng);
                        cu8.push((re * 127.5 + 127.5).round().clamp(0.0, 255.0) as u8);
                        cu8.push((im * 127.5 + 127.5).round().clamp(0.0, 255.0) as u8);
                    }
                    chunks.push(TestChunk { cu8, noise_db });
                }
                Arc::new(chunks)
            })
            .clone()
    }

    #[tokio::test]
    async fn spur_rejected_but_talk_and_faint_voice_recorded() {
        let _guard = TEST_LOCK.lock().await;
        ensure_config();
        reset_defaults();
        let cfg = config::global();
        cfg.wideband_peak_scan.store(false, Ordering::Relaxed);
        cfg.wideband_scan_dwell_ms.store(50, Ordering::Relaxed);
        let chunks = modulated_chunks();
        let device = Arc::new(FakeDevice::new("rtltcp", chunks, 0.0, 20));
        let engine = make_engine(device, wfm_profile(8.5, 100, 300, 1)).await;
        let client = attach_client(&engine.hub);
        let group = vec![
            item(102_200_000, "wfm", Some("SPUR")),
            item(102_500_000, "wfm", Some("WEAK")),
            item(102_800_000, "wfm", Some("TALK")),
        ];
        let groups = group_plan(&group, 3, SR as u64);
        assert_eq!(groups.len(), 1);
        let result = tokio::time::timeout(
            Duration::from_secs(25),
            scan_group(&engine, &groups[0], None),
        )
        .await
        .expect("modulated wideband scan timed out");
        result.unwrap();
        let mut freqs: Vec<u64> = engine.storage.list(None, 100).iter().map(|r| r.freq).collect();
        freqs.sort();
        assert_eq!(freqs, vec![102_500_000, 102_800_000]);
        let events = drain_events(&client);
        assert!(events.iter().all(|ev| ev
            .get("recording")
            .and_then(|r| r.get("freq"))
            .and_then(|v| v.as_u64())
            != Some(102_200_000)));
        reset_defaults();
    }

    #[tokio::test]
    async fn record_filter_settings_control_faint_voice_recording() {
        let _guard = TEST_LOCK.lock().await;
        ensure_config();
        reset_defaults();
        let mut filter = analysis::RecordFilter::default();
        filter.weak_enabled = false;
        let val = serde_json::to_value(&filter).unwrap();
        config::global().save_record_filter(&val).unwrap();
        let cfg = config::global();
        cfg.wideband_peak_scan.store(false, Ordering::Relaxed);
        cfg.wideband_scan_dwell_ms.store(50, Ordering::Relaxed);
        let chunks = modulated_chunks();
        let device = Arc::new(FakeDevice::new("rtltcp", chunks, 0.0, 20));
        let engine = make_engine(device, wfm_profile(8.5, 100, 300, 1)).await;
        let group = vec![
            item(102_200_000, "wfm", Some("SPUR")),
            item(102_500_000, "wfm", Some("WEAK")),
            item(102_800_000, "wfm", Some("TALK")),
        ];
        let groups = group_plan(&group, 3, SR as u64);
        let result = tokio::time::timeout(
            Duration::from_secs(25),
            scan_group(&engine, &groups[0], None),
        )
        .await
        .expect("modulated filter wideband scan timed out");
        result.unwrap();
        let freqs: Vec<u64> = engine.storage.list(None, 100).iter().map(|r| r.freq).collect();
        assert_eq!(freqs, vec![102_800_000]);
        reset_defaults();
    }

    #[tokio::test]
    async fn scan_loop_runs_wideband_path_for_multiple_profile_channels() {
        let _guard = TEST_LOCK.lock().await;
        ensure_config();
        reset_defaults();
        let cfg = config::global();
        cfg.wideband_scan_channels.store(2, Ordering::Relaxed);
        cfg.wideband_scan_dwell_ms.store(50, Ordering::Relaxed);
        cfg.wideband_peak_scan.store(true, Ordering::Relaxed);
        cfg.wideband_peak_observe_ms.store(200, Ordering::Relaxed);
        let device = Arc::new(ContinuousFakeDevice::new("rtltcp", 20));
        let profile = ScanProfile {
            name: "integration".into(),
            entries: vec![
                ScanEntry {
                    kind: "freq".into(),
                    freq: Some(102_400_000),
                    start: None,
                    end: None,
                    step: 12_500,
                    mode: "wfm".into(),
                    name: Some("A".into()),
                    enabled: true,
                    band_search: false,
                },
                ScanEntry {
                    kind: "freq".into(),
                    freq: Some(102_600_000),
                    start: None,
                    end: None,
                    step: 12_500,
                    mode: "wfm".into(),
                    name: Some("B".into()),
                    enabled: true,
                    band_search: false,
                },
            ],
            ignored_freqs: Vec::new(),
            squelch_db: 8.5,
            min_signal_ms: 100,
            hang_ms: 300,
            settle_ms: 0,
            measure_ms: 20,
            max_record_seconds: 1,
        };
        let engine = make_engine(device.clone(), profile).await;
        engine.start(false).await;
        let mut found = false;
        for _ in 0..1000 {
            let recs = engine.storage.list(None, 100);
            let freqs: HashSet<u64> = recs.iter().map(|r| r.freq).collect();
            if freqs.contains(&102_400_000) && freqs.contains(&102_600_000) {
                found = true;
                break;
            }
            tokio::time::sleep(Duration::from_millis(20)).await;
        }
        assert!(found, "wideband scan loop did not record both stations");
        engine.stop().await;
        let recs = engine.storage.list(None, 100);
        assert!(recs.len() >= 2);
        assert!(recs.iter().all(|r| r.wideband));
        assert_eq!(device.tune_count.load(Ordering::Relaxed), 1);
        reset_defaults();
    }

    // -- band search (`band_search: true`) ----------------------------------
    /// Continuous raw-IQ fake with a configurable span, block size and
    /// arbitrary FM stations at offsets (Hz) relative to the LO center.
    struct BandFakeDevice {
        info: StdMutex<SdrInfo>,
        index: AtomicU64,
        rng: StdMutex<StdRng>,
        sample_rate: u64,
        block: usize,
        read_delay_ms: u64,
        stations: Vec<(f64, f64)>,
        tune_count: AtomicUsize,
    }

    impl BandFakeDevice {
        fn new(
            driver: &str,
            sample_rate: u64,
            block: usize,
            delay_ms: u64,
            stations: &[(f64, f64)],
        ) -> Self {
            Self {
                info: StdMutex::new(SdrInfo {
                    id: "fake-band".into(),
                    name: "Fake Band SDR".into(),
                    driver: driver.into(),
                    min_freq: 24_000_000,
                    max_freq: 1_700_000_000,
                    sample_rate,
                    connected: true,
                    tuner: driver.into(),
                    max_sample_rate: sample_rate,
                    gain_db: None,
                }),
                index: AtomicU64::new(0),
                rng: StdMutex::new(StdRng::seed_from_u64(17)),
                sample_rate,
                block,
                read_delay_ms: delay_ms,
                stations: stations.to_vec(),
                tune_count: AtomicUsize::new(0),
            }
        }
    }

    #[async_trait::async_trait]
    impl SdrDevice for BandFakeDevice {
        fn info(&self) -> SdrInfo {
            self.info.lock().unwrap().clone()
        }
        async fn open(&self) -> Result<(), String> {
            Ok(())
        }
        async fn close(&self) -> Result<(), String> {
            Ok(())
        }
        async fn tune(&self, _freq: u64, _mode: &str) -> Result<(), String> {
            self.tune_count.fetch_add(1, Ordering::Relaxed);
            Ok(())
        }
        async fn read(&self) -> Result<AudioChunk, String> {
            if self.read_delay_ms > 0 {
                tokio::time::sleep(Duration::from_millis(self.read_delay_ms)).await;
            }
            let index = self.index.fetch_add(1, Ordering::Relaxed);
            let base = index * self.block as u64;
            let sr = self.sample_rate as f64;
            let mut rng = self.rng.lock().unwrap_or_else(|e| e.into_inner());
            let mut iq = Vec::with_capacity(self.block);
            for i in 0..self.block {
                let t = (base + i as u64) as f64 / sr;
                let dev = (FM_DEV / AUDIO_HZ) * (TWO_PI * AUDIO_HZ * t).sin();
                let mut re = 0.0f64;
                let mut im = 0.0f64;
                for &(offset, amp) in &self.stations {
                    let phase = TWO_PI * offset * t + dev;
                    re += amp * phase.cos();
                    im += amp * phase.sin();
                }
                re += 0.008 * fast_normal(&mut rng);
                im += 0.008 * fast_normal(&mut rng);
                iq.push(Complex32::new(re as f32, im as f32));
            }
            let noise_db =
                10.0 * ((0.008f64 * 0.008 * 2.0) * (200_000.0 / sr) + 1e-12).log10();
            let spectrum = displayed_panorama(&iq, 1024);
            Ok(AudioChunk {
                pcm: Vec::new(),
                rssi: -50.0,
                ts: now_ts(),
                spectrum: Some(spectrum),
                spectrum_bins: 1024,
                spectrum_span_hz: sr,
                noise_db: Some(noise_db),
                raw_iq: Some(Arc::new(iq)),
                raw_iq_scale: 1.0,
                ..Default::default()
            })
        }
        async fn drain(&self) -> Result<usize, String> {
            Ok(0)
        }
    }

    /// Wideband fake whose raw IQ is pure complex noise (demodulated audio is
    /// rejected by the noise gate, so a candidate never confirms) while its
    /// DISPLAYED panorama shows steady peaks at fixed offsets from the LO.
    /// Reproduces "candidates appear but nothing is recorded".
    struct NoisePeakFakeDevice {
        info: StdMutex<SdrInfo>,
        index: AtomicU64,
        rng: StdMutex<StdRng>,
        sample_rate: u64,
        block: usize,
        read_delay_ms: u64,
        bins: usize,
        peaks: Vec<(f64, f64)>,
        tune_count: AtomicUsize,
        reads: AtomicU64,
    }

    impl NoisePeakFakeDevice {
        fn new(sample_rate: u64, block: usize, delay_ms: u64, peaks: &[(f64, f64)]) -> Self {
            Self {
                info: StdMutex::new(SdrInfo {
                    id: "fake-noise-peaks".into(),
                    name: "Fake Noise+Peaks SDR".into(),
                    driver: "rtltcp".into(),
                    min_freq: 24_000_000,
                    max_freq: 1_700_000_000,
                    sample_rate,
                    connected: true,
                    tuner: "rtltcp".into(),
                    max_sample_rate: sample_rate,
                    gain_db: None,
                }),
                index: AtomicU64::new(0),
                rng: StdMutex::new(StdRng::seed_from_u64(51)),
                sample_rate,
                block,
                read_delay_ms: delay_ms,
                bins: 1024,
                peaks: peaks.to_vec(),
                tune_count: AtomicUsize::new(0),
                reads: AtomicU64::new(0),
            }
        }
    }

    #[async_trait::async_trait]
    impl SdrDevice for NoisePeakFakeDevice {
        fn info(&self) -> SdrInfo {
            self.info.lock().unwrap().clone()
        }
        async fn open(&self) -> Result<(), String> {
            Ok(())
        }
        async fn close(&self) -> Result<(), String> {
            Ok(())
        }
        async fn tune(&self, _freq: u64, _mode: &str) -> Result<(), String> {
            self.tune_count.fetch_add(1, Ordering::Relaxed);
            Ok(())
        }
        async fn read(&self) -> Result<AudioChunk, String> {
            if self.read_delay_ms > 0 {
                tokio::time::sleep(Duration::from_millis(self.read_delay_ms)).await;
            }
            let index = self.index.fetch_add(1, Ordering::Relaxed);
            self.reads.fetch_add(1, Ordering::Relaxed);
            let sr = self.sample_rate as f64;
            let mut rng = self.rng.lock().unwrap_or_else(|e| e.into_inner());
            // Pure noise: FM demod of complex Gaussian noise stays noise, which
            // the noise gate classifies as non-signal.
            let mut noise_rng = StdRng::seed_from_u64(index.wrapping_mul(0x9e37) ^ 0x51);
            let mut iq = Vec::with_capacity(self.block);
            for _ in 0..self.block {
                let re = 0.01 * fast_normal(&mut noise_rng);
                let im = 0.01 * fast_normal(&mut noise_rng);
                iq.push(Complex32::new(re as f32, im as f32));
            }
            // Displayed panorama: 0 dB baseline (byte ~64) + steady peaks.
            let n = self.bins;
            let mut spectrum: Vec<u8> = (0..n)
                .map(|_| (64 + rng.gen_range(-4..=4)).clamp(0, 255) as u8)
                .collect();
            for &(offset_hz, height_db) in &self.peaks {
                let center =
                    (offset_hz / sr * n as f64).round_ties_even() as i64 + (n / 2) as i64;
                let byte = (((height_db - SPECTRUM_LO_DB)
                    / (SPECTRUM_HI_DB - SPECTRUM_LO_DB))
                    * 255.0)
                    .clamp(0.0, 255.0) as u8;
                let shoulder = byte.saturating_sub(12);
                for (d, val) in [(-1i64, shoulder), (0, byte), (1, shoulder)] {
                    let idx = center + d;
                    if idx >= 0 && (idx as usize) < n {
                        spectrum[idx as usize] = spectrum[idx as usize].max(val);
                    }
                }
            }
            Ok(AudioChunk {
                pcm: Vec::new(),
                rssi: -50.0,
                ts: now_ts(),
                spectrum: Some(spectrum),
                spectrum_bins: n,
                spectrum_span_hz: sr,
                noise_db: Some(-110.0),
                raw_iq: Some(Arc::new(iq)),
                raw_iq_scale: 1.0,
                ..Default::default()
            })
        }
    }

    fn band_entry(freq: u64, mode: &str, name: Option<&str>, band_search: bool) -> ScanEntry {
        ScanEntry {
            kind: "freq".into(),
            freq: Some(freq),
            start: None,
            end: None,
            step: 12_500,
            mode: mode.into(),
            name: name.map(|s| s.to_string()),
            enabled: true,
            band_search,
        }
    }

    async fn wait_for_record(
        engine: &Arc<Engine>,
        timeout: Duration,
        pred: impl Fn(&RecordingInfo) -> bool,
    ) -> Option<RecordingInfo> {
        let deadline = Instant::now() + timeout;
        loop {
            if let Some(rec) = engine.storage.list(None, 200).into_iter().find(|r| pred(r)) {
                return Some(rec);
            }
            if Instant::now() >= deadline {
                return None;
            }
            tokio::time::sleep(Duration::from_millis(20)).await;
        }
    }

    fn tone_iq(n: usize, sample_rate: f64, tones: &[(f64, f64)]) -> Vec<Complex32> {
        let mut rng = StdRng::seed_from_u64(29);
        let mut iq = Vec::with_capacity(n);
        for i in 0..n {
            let t = i as f64 / sample_rate;
            let mut re = 0.0f64;
            let mut im = 0.0f64;
            for &(offset, amp) in tones {
                let phase = TWO_PI * offset * t;
                re += amp * phase.cos();
                im += amp * phase.sin();
            }
            re += 0.008 * fast_normal(&mut rng);
            im += 0.008 * fast_normal(&mut rng);
            iq.push(Complex32::new(re as f32, im as f32));
        }
        iq
    }

    #[test]
    fn band_search_peak_finder_maps_bins_to_hz() {
        let sr = 2_400_000.0;
        let center = 145_500_000u64;
        let n = 65_536usize;
        // bin -> Hz mapping: fftshift middle bin is the LO center.
        let nfft = band_search_fft_bins(n, sr, 12_500.0);
        assert!(nfft >= 256);
        let bin_hz = sr / nfft as f64;
        assert_eq!(band_search_bin_to_hz(center, nfft / 2, nfft, sr), center as f64);
        assert!(
            (band_search_bin_to_hz(center, nfft / 2 + 100, nfft, sr)
                - (center as f64 + 100.0 * bin_hz))
                .abs()
                < 1e-6
        );
        assert!(
            (band_search_bin_to_hz(center, nfft / 2 - 100, nfft, sr)
                - (center as f64 - 100.0 * bin_hz))
                .abs()
                < 1e-6
        );

        // Displayed panorama for the same span (1024 bins = 2.34 kHz/bin).
        let display = |iq: &[Complex32]| displayed_panorama(iq, 1024);

        // Positive offset.
        let iq = tone_iq(n, sr, &[(350_300.0, 0.25)]);
        let pano = display(&iq);
        let peaks = band_search_peaks(&iq, &pano, center, sr, sr, 12_500.0, 8.5);
        assert!(!peaks.is_empty(), "no peak found for +350.3 kHz tone");
        let target = center as i64 + 350_300;
        let best = peaks
            .iter()
            .min_by_key(|(_, f)| (*f as i64 - target).abs())
            .unwrap();
        assert!(
            (best.1 as i64 - target).abs() <= 1500,
            "peak {best:?} not within 1.5 kHz of {target}"
        );
        assert!(best.0 > 20.0, "unexpectedly weak SNR: {best:?}");

        // Negative offset.
        let iq = tone_iq(n, sr, &[(-612_400.0, 0.22)]);
        let pano = display(&iq);
        let peaks = band_search_peaks(&iq, &pano, center, sr, sr, 12_500.0, 8.5);
        let target = center as i64 - 612_400;
        let best = peaks
            .iter()
            .min_by_key(|(_, f)| (*f as i64 - target).abs())
            .expect("no peak found for -612.4 kHz tone");
        assert!(
            (best.1 as i64 - target).abs() <= 1500,
            "peak {best:?} not within 1.5 kHz of {target}"
        );

        // Wide 10 MHz span (like a Fobos): +3 MHz and -1.25 MHz tones inside
        // a WFM channel map to their true absolute frequencies.
        let wide_sr = 10_000_000.0;
        let wide_n = 131_072usize;
        // The weaker signal stays below the +30 dB display saturation so the
        // visible peak heights (reported SNR) order them.
        let iq = tone_iq(wide_n, wide_sr, &[(3_000_000.0, 0.30), (-1_250_000.0, 0.005)]);
        let pano = display(&iq);
        let peaks = band_search_peaks(&iq, &pano, center, wide_sr, wide_sr, 200_000.0, 8.5);
        assert_eq!(peaks.len(), 2, "expected two peaks: {peaks:?}");
        let positive = center as i64 + 3_000_000;
        let negative = center as i64 - 1_250_000;
        assert!((peaks[0].1 as i64 - positive).abs() <= 4000, "peaks {peaks:?}");
        assert!((peaks[1].1 as i64 - negative).abs() <= 4000, "peaks {peaks:?}");
        assert!(peaks[0].0 > peaks[1].0, "strongest peak must rank first: {peaks:?}");
        // Reported score is the visible peak height on the displayed panorama
        // (within one byte of rounding), clamped by the display's +30 dB top.
        for (score, freq) in &peaks {
            let (visible, _) =
                displayed_channel_peak_db(&pano, center, wide_sr, *freq, 200_000.0)
                    .expect("visible height");
            assert!((score - visible).abs() <= 0.2, "score {score} vs visible {visible}");
            assert!(*score <= SPECTRUM_HI_DB + 0.2);
        }

        // Zero-IF DC spike (LO leakage) does not become a peak: the displayed
        // DC artifact (±2 bins around the LO center) is ignored.
        let mut iq = tone_iq(wide_n, wide_sr, &[]);
        for c in iq.iter_mut() {
            c.re += 1.2;
        }
        let pano = display(&iq);
        let peaks = band_search_peaks(&iq, &pano, center, wide_sr, wide_sr, 200_000.0, 8.5);
        assert!(peaks.is_empty(), "DC spike must be suppressed: {peaks:?}");

        // Threshold is applied to the visible peak height on the displayed
        // panorama (which clamps at SPECTRUM_HI_DB, so 60 dB rejects all).
        let iq = tone_iq(n, sr, &[(200_000.0, 0.01)]);
        let pano = display(&iq);
        let weak = band_search_peaks(&iq, &pano, center, sr, sr, 12_500.0, 8.5);
        let strict = band_search_peaks(&iq, &pano, center, sr, sr, 12_500.0, 60.0);
        assert!(weak.len() >= 1);
        assert!(strict.is_empty(), "strict threshold must reject weak peak: {strict:?}");
    }

    #[tokio::test]
    async fn band_search_single_entry_records_offset_signal() {
        let _guard = TEST_LOCK.lock().await;
        ensure_config();
        reset_defaults();
        let cfg = config::global();
        cfg.wideband_scan_channels.store(1, Ordering::Relaxed);
        cfg.wideband_peak_scan.store(true, Ordering::Relaxed);
        cfg.wideband_peak_observe_ms.store(200, Ordering::Relaxed);
        // 10 MHz span: signal at the configured frequency and a stronger one
        // +3 MHz away. Only one channel slot: the offset signal wins.
        let device = Arc::new(BandFakeDevice::new(
            "rtltcp",
            10_000_000,
            65_536,
            8,
            &[(0.0, 0.20), (3_000_000.0, 0.34)],
        ));
        let mut profile = wfm_profile(8.5, 100, 250, 1);
        profile.entries = vec![band_entry(145_500_000, "wfm", Some("BandEntry"), true)];
        let engine = make_engine(device.clone(), profile).await;
        engine.start(false).await;
        let rec = wait_for_record(&engine, Duration::from_secs(12), |r| {
            (r.freq as i64 - 148_500_000).abs() <= 5_000
        })
        .await;
        engine.stop().await;
        let rec = rec.expect("band search did not record the +3 MHz offset signal");
        assert_eq!(rec.mode, "wfm");
        assert_eq!(rec.name.as_deref(), Some("BandEntry"));
        assert!(rec.wideband);
        assert!(rec.duration_ms >= 100, "duration {}", rec.duration_ms);
        assert!(std::path::Path::new(&rec.path).exists(), "missing {}", rec.path);
        assert!(device.tune_count.load(Ordering::Relaxed) >= 1);
        reset_defaults();
    }

    #[tokio::test]
    async fn band_search_records_distant_signal_when_configured_freq_is_empty() {
        let _guard = TEST_LOCK.lock().await;
        ensure_config();
        reset_defaults();
        let cfg = config::global();
        cfg.wideband_scan_channels.store(2, Ordering::Relaxed);
        cfg.wideband_peak_scan.store(true, Ordering::Relaxed);
        cfg.wideband_peak_observe_ms.store(200, Ordering::Relaxed);
        // Nothing at the configured 145.5 MHz; only a signal at +2.6 MHz.
        let device = Arc::new(BandFakeDevice::new(
            "rtltcp",
            10_000_000,
            65_536,
            8,
            &[(2_600_000.0, 0.28)],
        ));
        let mut profile = wfm_profile(8.5, 100, 250, 1);
        profile.entries = vec![band_entry(145_500_000, "wfm", None, true)];
        let engine = make_engine(device, profile).await;
        engine.start(false).await;
        let rec = wait_for_record(&engine, Duration::from_secs(12), |r| {
            (r.freq as i64 - 148_100_000).abs() <= 5_000
        })
        .await;
        let records = engine.storage.list(None, 200);
        engine.stop().await;
        let rec = rec.expect("band search did not record the nearby +2.6 MHz signal");
        assert!((rec.freq as i64 - 148_100_000).abs() <= 5_000, "freq {}", rec.freq);
        assert!(rec.name.is_none());
        assert!(rec.wideband);
        assert!(
            records.iter().all(|r| (r.freq as i64 - 145_500_000).abs() > 100_000),
            "nothing should be recorded at the empty configured frequency"
        );
        reset_defaults();
    }

    #[tokio::test]
    async fn band_search_false_keeps_profile_only_wideband_behavior() {
        let _guard = TEST_LOCK.lock().await;
        ensure_config();
        reset_defaults();
        let cfg = config::global();
        cfg.wideband_scan_channels.store(3, Ordering::Relaxed);
        cfg.wideband_peak_scan.store(true, Ordering::Relaxed);
        cfg.wideband_peak_observe_ms.store(200, Ordering::Relaxed);
        // Tile center for the two normal profile entries 145.0 / 146.0 MHz
        // is 145.5 MHz. Stations: both profile freqs + a strong out-of-profile
        // signal at 148.5 MHz (+3 MHz from the tile center).
        let device = Arc::new(BandFakeDevice::new(
            "rtltcp",
            10_000_000,
            65_536,
            8,
            &[(-500_000.0, 0.28), (500_000.0, 0.28), (3_000_000.0, 0.40)],
        ));
        // Explicit false and a missing key (legacy client) are equivalent.
        let profile = ScanProfile::from_value(&json!({
            "name": "legacy",
            "entries": [
                {
                    "kind": "freq", "freq": 145_000_000u64, "mode": "wfm",
                    "name": "A", "enabled": true, "band_search": false
                },
                {
                    "kind": "freq", "freq": 146_000_000u64, "mode": "wfm",
                    "name": "B", "enabled": true
                }
            ],
            "squelch_db": 8.5,
            "min_signal_ms": 100,
            "hang_ms": 250,
            "settle_ms": 0,
            "measure_ms": 20,
            "max_record_seconds": 1
        }))
        .unwrap();
        assert!(profile.entries.iter().all(|e| !e.band_search));
        let engine = make_engine(device, profile).await;
        engine.start(false).await;
        // Wait until both profile frequencies were recorded.
        let deadline = Instant::now() + Duration::from_secs(12);
        let mut found_both = false;
        while Instant::now() < deadline {
            let recs = engine.storage.list(None, 200);
            let a = recs.iter().any(|r| (r.freq as i64 - 145_000_000).abs() <= 5_000);
            let b = recs.iter().any(|r| (r.freq as i64 - 146_000_000).abs() <= 5_000);
            if a && b {
                found_both = true;
                break;
            }
            tokio::time::sleep(Duration::from_millis(20)).await;
        }
        // Give the scanner a little extra time to prove it does not record the
        // out-of-profile station when band_search is off.
        tokio::time::sleep(Duration::from_millis(400)).await;
        let records = engine.storage.list(None, 200);
        engine.stop().await;
        assert!(found_both, "normal wideband scan did not record both profile freqs");
        for rec in &records {
            let near_profile = (rec.freq as i64 - 145_000_000).abs() <= 5_000
                || (rec.freq as i64 - 146_000_000).abs() <= 5_000;
            assert!(near_profile, "unexpected out-of-profile recording at {} Hz", rec.freq);
        }
        assert!(
            records.iter().all(|r| (r.freq as i64 - 148_500_000).abs() > 100_000),
            "band_search=false must not record the nearby +3 MHz signal"
        );
        reset_defaults();
    }

    #[tokio::test]
    async fn band_search_limits_active_channels_and_records_all_peaks() {
        let _guard = TEST_LOCK.lock().await;
        ensure_config();
        reset_defaults();
        let cfg = config::global();
        cfg.wideband_scan_channels.store(2, Ordering::Relaxed);
        cfg.wideband_peak_scan.store(true, Ordering::Relaxed);
        cfg.wideband_peak_observe_ms.store(100, Ordering::Relaxed);
        let device = Arc::new(BandFakeDevice::new(
            "rtltcp",
            10_000_000,
            65_536,
            8,
            &[
                (-3_000_000.0, 0.34),
                (-1_000_000.0, 0.31),
                (1_000_000.0, 0.30),
                (3_000_000.0, 0.28),
            ],
        ));
        let mut profile = wfm_profile(8.5, 100, 250, 1);
        profile.entries = vec![band_entry(145_500_000, "wfm", Some("Band"), true)];
        let engine = make_engine(device, profile).await;
        let client = attach_client(&engine.hub);
        engine.start(false).await;
        let targets = [
            142_500_000i64,
            144_500_000,
            146_500_000,
            148_500_000,
        ];
        let deadline = Instant::now() + Duration::from_secs(20);
        let mut all_found = false;
        while Instant::now() < deadline {
            let recs = engine.storage.list(None, 200);
            all_found = targets.iter().all(|t| {
                recs.iter().any(|r| (r.freq as i64 - *t).abs() <= 8_000)
            });
            if all_found {
                break;
            }
            tokio::time::sleep(Duration::from_millis(20)).await;
        }
        let events = drain_events(&client);
        let records = engine.storage.list(None, 200);
        engine.stop().await;
        assert!(all_found, "expected all four peaks recorded, got {:?}", records.iter().map(|r| r.freq).collect::<Vec<_>>());
        let mut current = 0i32;
        let mut max_concurrent = 0i32;
        for ev in &events {
            match ev.get("type").and_then(|v| v.as_str()) {
                Some("signal_start") => {
                    current += 1;
                    max_concurrent = max_concurrent.max(current);
                }
                Some("signal_end") | Some("signal_discard") => {
                    // Only confirmed recordings had a signal_start / rec id.
                    if ev.get("rec_id").is_some() || ev.get("recording").is_some() {
                        current = (current - 1).max(0);
                    }
                }
                _ => {}
            }
        }
        assert!(
            max_concurrent <= 2,
            "wideband_scan_channels=2 exceeded: max concurrent recordings {max_concurrent}"
        );
        for rec in &records {
            assert!(rec.wideband);
            assert_eq!(rec.name.as_deref(), Some("Band"));
            assert!(
                targets.iter().any(|t| (rec.freq as i64 - *t).abs() <= 8_000),
                "unexpected recording at {} Hz",
                rec.freq
            );
        }
        reset_defaults();
    }

    #[tokio::test]
    async fn wideband_tile_snapshot_tracks_scan_tile_and_candidate_to_recording() {
        let _guard = TEST_LOCK.lock().await;
        ensure_config();
        reset_defaults();
        let cfg = config::global();
        cfg.wideband_peak_scan.store(true, Ordering::Relaxed);
        cfg.wideband_scan_dwell_ms.store(50, Ordering::Relaxed);
        cfg.wideband_scan_channels.store(2, Ordering::Relaxed);
        cfg.wideband_peak_observe_ms.store(200, Ordering::Relaxed);
        let device = Arc::new(ContinuousFakeDevice::new("rtltcp", 20));
        let engine = make_engine(device.clone(), wfm_profile(8.5, 100, 300, 10)).await;
        let client = attach_client(&engine.hub);
        let plan = vec![vec![
            item(102_400_000, "wfm", Some("A")),
            item(102_600_000, "wfm", Some("B")),
        ]];
        let eng = engine.clone();
        let task = tokio::spawn(async move {
            scan_tile(&eng, plan, Some(102_500_000), true, None).await
        });
        let mut saw_tile = false;
        let mut saw_candidate = false;
        let mut saw_recording = false;
        let deadline = Instant::now() + Duration::from_secs(10);
        while Instant::now() < deadline && !(saw_candidate && saw_recording) {
            let snap = engine.snapshot().await;
            if let Some(tile) = snap["scan_tile"].as_object() {
                saw_tile = true;
                assert_eq!(tile["center_hz"], json!(102_500_000u64));
                assert_eq!(tile["span_hz"], json!(SRF));
                // The scan band covers exactly the profile frequencies in this
                // tile, not the full hardware tile window.
                let low = tile["low_hz"].as_f64().expect("low_hz");
                let high = tile["high_hz"].as_f64().expect("high_hz");
                assert!((low - 102_400_000.0).abs() < 1.0, "low {low}");
                assert!((high - 102_600_000.0).abs() < 1.0, "high {high}");
                assert_eq!(tile["band_search"], json!(false));
                assert_eq!(tile["entry_freq"], Value::Null);
                assert_eq!(tile["name"], Value::Null);
                assert_eq!(tile["mode"], json!("wfm"));
                let active = snap["active_channels"]
                    .as_array()
                    .expect("active_channels array");
                for ch in active {
                    let freq = ch["freq"].as_u64().expect("freq");
                    assert!(
                        freq == 102_400_000 || freq == 102_600_000,
                        "unexpected active channel frequency {freq}"
                    );
                    assert_eq!(ch["band_search"], json!(false));
                    assert_eq!(ch["kind"], json!("profile"));
                    assert_eq!(ch["mode"], json!("wfm"));
                    assert!(ch["snr"].is_number(), "snr missing: {ch}");
                    let spectral = ch["spectral_snr"]
                        .as_f64()
                        .unwrap_or_else(|| panic!("spectral_snr missing: {ch}"));
                    assert!(
                        spectral >= 8.5,
                        "peak candidate spectral SNR below profile squelch: {ch}"
                    );
                    match ch["state"].as_str().expect("state") {
                        "candidate" => saw_candidate = true,
                        "recording" => saw_recording = true,
                        other => panic!("unexpected active state {other}"),
                    }
                }
            }
            tokio::time::sleep(Duration::from_millis(5)).await;
        }
        assert!(saw_tile, "scan_tile never became an object during the tile");
        assert!(saw_candidate, "candidate state never observed in active_channels");
        assert!(saw_recording, "recording state never observed in active_channels");
        engine.stop().await;
        let joined = tokio::time::timeout(Duration::from_secs(5), task)
            .await
            .expect("tile task did not stop")
            .expect("join failed");
        joined.unwrap();
        let snap = engine.snapshot().await;
        assert_eq!(snap["scan_tile"], Value::Null, "scan_tile must clear after tile");
        assert_eq!(snap["active_channels"], json!([]));
        let events = drain_events(&client);
        let states: Vec<&Value> = events
            .iter()
            .filter(|ev| ev.get("type").and_then(|v| v.as_str()) == Some("state"))
            .collect();
        assert!(!states.is_empty(), "expected state messages");
        assert!(
            states.iter().any(|s| s.get("scan_tile").map(|t| t.is_object()).unwrap_or(false)),
            "WS state must carry scan_tile"
        );
        assert!(
            states.iter().any(|s| s
                .get("active_channels")
                .and_then(|a| a.as_array())
                .map(|a| !a.is_empty())
                .unwrap_or(false)),
            "WS state must carry active_channels while active"
        );
        reset_defaults();
    }

    #[tokio::test]
    async fn non_peak_wideband_tile_snapshot_tracks_activity() {
        let _guard = TEST_LOCK.lock().await;
        ensure_config();
        reset_defaults();
        let cfg = config::global();
        cfg.wideband_peak_scan.store(false, Ordering::Relaxed);
        cfg.wideband_scan_dwell_ms.store(250, Ordering::Relaxed);
        let device = Arc::new(ContinuousFakeDevice::new("rtltcp", 20));
        let engine = make_engine(device.clone(), wfm_profile(8.5, 100, 250, 1)).await;
        let batches = vec![vec![
            item(102_400_000, "wfm", Some("A")),
            item(102_600_000, "wfm", Some("B")),
        ]];
        let eng = engine.clone();
        let task = tokio::spawn(async move {
            scan_tile(&eng, batches, Some(102_500_000), false, Some(1.5)).await
        });
        let mut saw_tile = false;
        let mut saw_candidate = false;
        let mut saw_recording = false;
        let deadline = Instant::now() + Duration::from_secs(10);
        while Instant::now() < deadline && !(task.is_finished() && saw_recording) {
            let snap = engine.snapshot().await;
            if let Some(tile) = snap["scan_tile"].as_object() {
                saw_tile = true;
                assert_eq!(tile["center_hz"], json!(102_500_000u64));
                assert_eq!(tile["band_search"], json!(false));
                assert_eq!(tile["mode"], json!("wfm"));
            }
            if let Some(active) = snap["active_channels"].as_array() {
                for ch in active {
                    assert_eq!(ch["kind"], json!("profile"));
                    assert_eq!(ch["band_search"], json!(false));
                    // Non-peak batches have no spectral prefilter -> null.
                    assert!(
                        ch.get("spectral_snr").is_some(),
                        "spectral_snr field must always be present: {ch}"
                    );
                    assert_eq!(ch["spectral_snr"], Value::Null);
                    match ch["state"].as_str().unwrap_or("") {
                        "candidate" => saw_candidate = true,
                        "recording" => saw_recording = true,
                        _ => {}
                    }
                }
            }
            if task.is_finished() {
                break;
            }
            tokio::time::sleep(Duration::from_millis(5)).await;
        }
        let joined = tokio::time::timeout(Duration::from_secs(10), task)
            .await
            .expect("non-peak tile timed out")
            .expect("join failed");
        joined.unwrap();
        assert!(saw_tile, "scan_tile missing during non-peak tile");
        assert!(saw_candidate, "candidate state never observed in non-peak tile");
        assert!(saw_recording, "recording state never observed in non-peak tile");
        let snap = engine.snapshot().await;
        assert_eq!(snap["scan_tile"], Value::Null);
        assert_eq!(snap["active_channels"], json!([]));
        reset_defaults();
    }

    #[tokio::test]
    async fn band_search_snapshot_tracks_peak_candidate_and_recording() {
        let _guard = TEST_LOCK.lock().await;
        ensure_config();
        reset_defaults();
        let cfg = config::global();
        cfg.wideband_scan_channels.store(2, Ordering::Relaxed);
        cfg.wideband_peak_scan.store(true, Ordering::Relaxed);
        cfg.wideband_peak_observe_ms.store(100, Ordering::Relaxed);
        let device = Arc::new(BandFakeDevice::new(
            "rtltcp",
            10_000_000,
            65_536,
            8,
            &[(2_600_000.0, 0.28)],
        ));
        let engine = make_engine(device.clone(), wfm_profile(8.5, 100, 250, 1)).await;
        let eng = engine.clone();
        let tile = BandSearchTile {
            freq: 145_500_000,
            mode: "wfm".into(),
            name: Some("BandEntry".into()),
        };
        let task = tokio::spawn(async move {
            scan_band_search(&eng, &tile, true, None).await
        });
        let mut saw_tile = false;
        let mut saw_candidate = false;
        let mut saw_recording = false;
        let deadline = Instant::now() + Duration::from_secs(15);
        while Instant::now() < deadline && !(saw_candidate && saw_recording) {
            let snap = engine.snapshot().await;
            if let Some(tile) = snap["scan_tile"].as_object() {
                saw_tile = true;
                assert_eq!(tile["center_hz"], json!(145_500_000u64));
                assert_eq!(tile["span_hz"], json!(10_000_000.0));
                assert_eq!(tile["low_hz"], json!(140_500_000.0));
                assert_eq!(tile["high_hz"], json!(150_500_000.0));
                assert_eq!(tile["band_search"], json!(true));
                assert_eq!(tile["entry_freq"], json!(145_500_000u64));
                assert_eq!(tile["name"], json!("BandEntry"));
                assert_eq!(tile["mode"], json!("wfm"));
                let active = snap["active_channels"]
                    .as_array()
                    .expect("active_channels array");
                for ch in active {
                    assert_eq!(ch["band_search"], json!(true));
                    assert_eq!(ch["kind"], json!("peak"));
                    assert_eq!(ch["name"], json!("BandEntry"));
                    assert_eq!(ch["mode"], json!("wfm"));
                    assert!(ch["snr"].is_number(), "snr missing: {ch}");
                    let spectral = ch["spectral_snr"]
                        .as_f64()
                        .unwrap_or_else(|| panic!("spectral_snr missing: {ch}"));
                    assert!(
                        spectral >= 8.5,
                        "band_search candidate spectral SNR below profile squelch: {ch}"
                    );
                    let freq = ch["freq"].as_u64().expect("peak freq");
                    assert!(
                        (freq as i64 - 148_100_000).abs() <= 15_000,
                        "band_search active freq {freq} is not the found peak"
                    );
                    match ch["state"].as_str().expect("state") {
                        "candidate" => saw_candidate = true,
                        "recording" => saw_recording = true,
                        other => panic!("unexpected active state {other}"),
                    }
                }
            }
            tokio::time::sleep(Duration::from_millis(5)).await;
        }
        assert!(saw_tile, "scan_tile never became an object during band_search");
        assert!(saw_candidate, "candidate state never observed for band_search peak");
        assert!(saw_recording, "recording state never observed for band_search peak");
        engine.stop().await;
        let joined = tokio::time::timeout(Duration::from_secs(5), task)
            .await
            .expect("band search task did not stop")
            .expect("join failed");
        joined.unwrap();
        let snap = engine.snapshot().await;
        assert_eq!(snap["scan_tile"], Value::Null, "scan_tile must clear after band_search");
        assert_eq!(snap["active_channels"], json!([]));
        reset_defaults();
    }

    #[tokio::test]
    async fn active_channel_infos_gate_candidates_and_expose_spectral_snr() {
        let _guard = TEST_LOCK.lock().await;
        ensure_config();
        let device = Arc::new(ContinuousFakeDevice::new("rtltcp", 0));
        let engine = make_engine(device, wfm_profile(8.5, 100, 250, 1)).await;
        let mut channel = WidebandChannel::new(
            engine.clone(),
            102_400_000,
            "wfm".into(),
            Some("A".into()),
            102_500_000,
            SR,
            1.0,
        )
        .await;
        channel.state = "candidate";
        channel.snr = 6.0;
        channel.spectral_snr = Some(12.36);
        assert!(
            active_channel_infos(std::slice::from_ref(&channel), false).is_empty(),
            "candidate must stay hidden before its first demodulated block"
        );
        channel.blocks_seen = 1;
        let list = active_channel_infos(std::slice::from_ref(&channel), false);
        assert_eq!(list.len(), 1);
        assert_eq!(list[0].state, "candidate");
        assert_eq!(list[0].snr, Some(6.0));
        assert_eq!(list[0].spectral_snr, Some(12.4));
        let json = list[0].to_json();
        assert_eq!(json["snr"], json!(6.0));
        assert_eq!(json["spectral_snr"], json!(12.4));
        // Recordings always stay listed, with or without processed blocks.
        channel.state = "recording";
        channel.blocks_seen = 0;
        let list = active_channel_infos(std::slice::from_ref(&channel), true);
        assert_eq!(list.len(), 1);
        assert_eq!(list[0].state, "recording");
        assert_eq!(list[0].kind, "peak");
        // Missing spectral SNR is serialised as null.
        channel.spectral_snr = None;
        let json = active_channel_infos(std::slice::from_ref(&channel), false)[0].to_json();
        assert_eq!(json["spectral_snr"], Value::Null);
    }

    #[tokio::test]
    async fn process_drops_candidate_when_live_squelch_exceeds_spectral_snr() {
        let _guard = TEST_LOCK.lock().await;
        ensure_config();
        let device = Arc::new(FakeDevice::new("rtltcp", Arc::new(Vec::new()), 0.0, 0));
        let engine = make_engine(device, wfm_profile(2.0, 100, 300, 2)).await;
        let mut channel = WidebandChannel::new(
            engine.clone(),
            102_400_000,
            "wfm".into(),
            None,
            102_500_000,
            SR,
            1.0,
        )
        .await;
        channel.spectral_snr = Some(5.0);
        let main = AudioChunk {
            pcm: Vec::new(),
            rssi: -40.0,
            ts: now_ts(),
            noise_db: Some(-80.0),
            ..Default::default()
        };
        let result = AudioChunk {
            pcm: vec![0u8; 840],
            rssi: -40.0,
            ts: now_ts(),
            ..Default::default()
        };
        let start = Instant::now();
        channel.process(&main, &result, start).await.unwrap();
        assert_eq!(channel.state, "candidate");
        assert_eq!(channel.blocks_seen, 1);
        let path = channel.path.clone().expect("candidate wav path");
        assert!(path.exists(), "candidate clip missing");
        // Raising the live profile squelch above spectral_snr must drop the
        // candidate on its next processed block (recording files removed).
        engine.profile.write().unwrap().squelch_db = 6.0;
        channel
            .process(&main, &result, start + Duration::from_millis(20))
            .await
            .unwrap();
        assert_eq!(channel.blocks_seen, 2);
        assert_eq!(channel.state, "idle");
        assert!(channel.visit_done);
        assert!(
            !path.exists(),
            "rejected candidate clip must be removed: {}",
            path.display()
        );
    }

    #[tokio::test]
    async fn raising_profile_squelch_drops_peak_candidates() {
        let _guard = TEST_LOCK.lock().await;
        ensure_config();
        reset_defaults();
        let cfg = config::global();
        cfg.wideband_peak_scan.store(true, Ordering::Relaxed);
        cfg.wideband_scan_dwell_ms.store(50, Ordering::Relaxed);
        cfg.wideband_scan_channels.store(2, Ordering::Relaxed);
        cfg.wideband_peak_observe_ms.store(100, Ordering::Relaxed);
        let device = Arc::new(ContinuousFakeDevice::new("rtltcp", 20));
        let engine = make_engine(device.clone(), wfm_profile(8.5, 100, 300, 10)).await;
        let plan = vec![vec![
            item(102_400_000, "wfm", Some("A")),
            item(102_600_000, "wfm", Some("B")),
        ]];
        let eng = engine.clone();
        let task = tokio::spawn(async move {
            scan_tile(&eng, plan, Some(102_500_000), true, None).await
        });
        // Wait until a candidate is visible with its spectral selection SNR.
        let deadline = Instant::now() + Duration::from_secs(10);
        let mut seen_spectral: Vec<f64> = Vec::new();
        while Instant::now() < deadline && seen_spectral.is_empty() {
            let snap = engine.snapshot().await;
            if let Some(active) = snap["active_channels"].as_array() {
                for ch in active {
                    if ch["state"] == "candidate" {
                        assert!(ch["snr"].is_number(), "demod snr missing: {ch}");
                        let spectral = ch["spectral_snr"]
                            .as_f64()
                            .unwrap_or_else(|| panic!("candidate without spectral_snr: {ch}"));
                        assert!(spectral >= 8.5, "candidate below profile squelch: {ch}");
                        seen_spectral.push(spectral);
                    }
                }
            }
            tokio::time::sleep(Duration::from_millis(5)).await;
        }
        assert!(
            !seen_spectral.is_empty(),
            "no candidate observed before raising the squelch"
        );
        // Raise the live profile squelch above every spectral SNR without a
        // reload: the running tile must drop its candidates immediately.
        engine.profile.write().unwrap().squelch_db = 60.0;
        let mut cleared = false;
        let mut stale: Option<Value> = None;
        let poll_deadline = Instant::now() + Duration::from_secs(2);
        while Instant::now() < poll_deadline {
            let snap = engine.snapshot().await;
            let below: Vec<Value> = snap["active_channels"]
                .as_array()
                .map(|arr| {
                    arr.iter()
                        .filter(|ch| ch["state"] == "candidate")
                        .filter(|ch| {
                            ch["spectral_snr"]
                                .as_f64()
                                .map(|s| s < 60.0)
                                .unwrap_or(true)
                        })
                        .cloned()
                        .collect()
                })
                .unwrap_or_default();
            if below.is_empty() {
                cleared = true;
                break;
            }
            stale = Some(below[0].clone());
            tokio::time::sleep(Duration::from_millis(3)).await;
        }
        // Once cleared, no below-threshold candidate may come back while the
        // raised squelch is in effect.
        let mut relapsed = false;
        for _ in 0..40 {
            let snap = engine.snapshot().await;
            if let Some(active) = snap["active_channels"].as_array() {
                for ch in active {
                    if ch["state"] == "candidate"
                        && ch["spectral_snr"]
                            .as_f64()
                            .map(|s| s < 60.0)
                            .unwrap_or(true)
                    {
                        relapsed = true;
                    }
                }
            }
            tokio::time::sleep(Duration::from_millis(5)).await;
        }
        engine.stop().await;
        let joined = tokio::time::timeout(Duration::from_secs(5), task)
            .await
            .expect("peak tile task did not stop")
            .expect("join failed");
        joined.unwrap();
        assert!(
            cleared,
            "candidates with spectral SNR below the raised squelch were not dropped: {stale:?}"
        );
        assert!(
            !relapsed,
            "a below-threshold candidate appeared after the squelch was raised"
        );
        assert_eq!(engine.snapshot().await["active_channels"], json!([]));
        reset_defaults();
    }

    #[tokio::test]
    async fn raising_profile_squelch_drops_band_search_candidates() {
        let _guard = TEST_LOCK.lock().await;
        ensure_config();
        reset_defaults();
        let cfg = config::global();
        cfg.wideband_scan_channels.store(2, Ordering::Relaxed);
        cfg.wideband_peak_scan.store(true, Ordering::Relaxed);
        cfg.wideband_peak_observe_ms.store(100, Ordering::Relaxed);
        let device = Arc::new(BandFakeDevice::new(
            "rtltcp",
            10_000_000,
            65_536,
            8,
            &[(2_600_000.0, 0.28)],
        ));
        let engine = make_engine(device.clone(), wfm_profile(8.5, 100, 250, 1)).await;
        let eng = engine.clone();
        let tile = BandSearchTile {
            freq: 145_500_000,
            mode: "wfm".into(),
            name: Some("BandEntry".into()),
        };
        let task = tokio::spawn(async move {
            scan_band_search(&eng, &tile, true, None).await
        });
        let deadline = Instant::now() + Duration::from_secs(10);
        let mut seen_spectral: Vec<f64> = Vec::new();
        while Instant::now() < deadline && seen_spectral.is_empty() {
            let snap = engine.snapshot().await;
            if let Some(active) = snap["active_channels"].as_array() {
                for ch in active {
                    if ch["state"] == "candidate" {
                        assert!(ch["snr"].is_number(), "demod snr missing: {ch}");
                        let spectral = ch["spectral_snr"]
                            .as_f64()
                            .unwrap_or_else(|| panic!("band_search candidate without spectral_snr: {ch}"));
                        assert!(spectral >= 8.5, "candidate below profile squelch: {ch}");
                        seen_spectral.push(spectral);
                    }
                }
            }
            tokio::time::sleep(Duration::from_millis(5)).await;
        }
        assert!(
            !seen_spectral.is_empty(),
            "no band_search candidate observed before raising the squelch"
        );
        engine.profile.write().unwrap().squelch_db = 60.0;
        let mut cleared = false;
        let mut stale: Option<Value> = None;
        let poll_deadline = Instant::now() + Duration::from_secs(2);
        while Instant::now() < poll_deadline {
            let snap = engine.snapshot().await;
            let below: Vec<Value> = snap["active_channels"]
                .as_array()
                .map(|arr| {
                    arr.iter()
                        .filter(|ch| ch["state"] == "candidate")
                        .filter(|ch| {
                            ch["spectral_snr"]
                                .as_f64()
                                .map(|s| s < 60.0)
                                .unwrap_or(true)
                        })
                        .cloned()
                        .collect()
                })
                .unwrap_or_default();
            if below.is_empty() {
                cleared = true;
                break;
            }
            stale = Some(below[0].clone());
            tokio::time::sleep(Duration::from_millis(3)).await;
        }
        let mut relapsed = false;
        for _ in 0..40 {
            let snap = engine.snapshot().await;
            if let Some(active) = snap["active_channels"].as_array() {
                for ch in active {
                    if ch["state"] == "candidate"
                        && ch["spectral_snr"]
                            .as_f64()
                            .map(|s| s < 60.0)
                            .unwrap_or(true)
                    {
                        relapsed = true;
                    }
                }
            }
            tokio::time::sleep(Duration::from_millis(5)).await;
        }
        engine.stop().await;
        let joined = tokio::time::timeout(Duration::from_secs(5), task)
            .await
            .expect("band search task did not stop")
            .expect("join failed");
        joined.unwrap();
        assert!(
            cleared,
            "band_search candidates with spectral SNR below the raised squelch were not dropped: {stale:?}"
        );
        assert!(
            !relapsed,
            "a below-threshold band_search candidate appeared after the squelch was raised"
        );
        assert_eq!(engine.snapshot().await["active_channels"], json!([]));
        reset_defaults();
    }

    // -- visit continuity: candidates never hold a tile/band -----------------

    #[test]
    fn visit_expired_only_extends_for_recordings() {
        // Visit time not reached: never expired.
        assert!(!visit_expired(0.5, 1.0, 20.0, false));
        assert!(!visit_expired(0.5, 1.0, 20.0, true));
        // Time is up and only candidates/idle channels remain: expired.
        assert!(visit_expired(1.0, 1.0, 20.0, false));
        assert!(visit_expired(1.5, 1.0, 20.0, false));
        // A confirmed recording extends the visit up to visit + margin.
        assert!(!visit_expired(1.5, 1.0, 20.0, true));
        assert!(!visit_expired(20.9, 1.0, 20.0, true));
        assert!(visit_expired(21.0, 1.0, 20.0, true));
    }

    #[tokio::test]
    async fn peak_candidates_without_recording_do_not_hold_tile_visit() {
        let _guard = TEST_LOCK.lock().await;
        ensure_config();
        reset_defaults();
        let cfg = config::global();
        cfg.wideband_peak_scan.store(true, Ordering::Relaxed);
        cfg.wideband_scan_dwell_ms.store(50, Ordering::Relaxed);
        cfg.wideband_scan_channels.store(4, Ordering::Relaxed);
        cfg.wideband_peak_observe_ms.store(100, Ordering::Relaxed);
        // Noise audio is rejected by the noise gate (hold ~0.8 s), while the
        // displayed panorama shows steady peaks at both profile channels: a
        // candidate is pending when the 0.6 s visit expires.
        let device = Arc::new(NoisePeakFakeDevice::new(
            SR as u64,
            32_768,
            15,
            &[(-100_000.0, 24.0), (100_000.0, 22.0)],
        ));
        let engine = make_engine(device, wfm_profile(8.5, 100, 300, 10)).await;
        let client = attach_client(&engine.hub);
        let plan = vec![vec![
            item(102_400_000, "wfm", Some("A")),
            item(102_600_000, "wfm", Some("B")),
        ]];
        let eng = engine.clone();
        let started = Instant::now();
        let task = tokio::spawn(async move {
            scan_tile(&eng, plan, Some(102_500_000), false, Some(0.6)).await
        });
        let mut saw_candidate = false;
        let deadline = Instant::now() + Duration::from_secs(4);
        while Instant::now() < deadline && !saw_candidate {
            let snap = engine.snapshot().await;
            if let Some(active) = snap["active_channels"].as_array() {
                for ch in active {
                    assert_eq!(ch["state"], json!("candidate"));
                    let spectral = ch["spectral_snr"].as_f64().expect("spectral_snr");
                    assert!(spectral >= 8.5, "candidate below squelch: {ch}");
                    saw_candidate = true;
                }
            }
            tokio::time::sleep(Duration::from_millis(3)).await;
        }
        assert!(saw_candidate, "no candidate observed before the visit ended");
        let joined = tokio::time::timeout(Duration::from_secs(4), task)
            .await
            .expect("tile visit was held by unconfirmed candidates")
            .expect("join failed");
        joined.unwrap();
        let elapsed = started.elapsed().as_secs_f64();
        // Old candidate-busy logic held the tile for visit + 20 s.
        assert!(
            elapsed < 2.0,
            "tile visit took {elapsed:.2}s with only unconfirmed candidates"
        );
        assert_eq!(engine.storage.count(), 0);
        let events = drain_events(&client);
        assert!(
            events.iter().all(|ev| {
                let ty = ev.get("type").and_then(|v| v.as_str());
                ty != Some("signal_start") && ty != Some("signal_end")
            }),
            "aborted candidates must not emit start/end events: {events:?}"
        );
        assert_eq!(engine.snapshot().await["active_channels"], json!([]));
        reset_defaults();
    }

    #[tokio::test]
    async fn band_search_candidates_without_recording_do_not_hold_visit() {
        let _guard = TEST_LOCK.lock().await;
        ensure_config();
        reset_defaults();
        let cfg = config::global();
        cfg.wideband_scan_channels.store(2, Ordering::Relaxed);
        cfg.wideband_peak_scan.store(true, Ordering::Relaxed);
        cfg.wideband_peak_observe_ms.store(100, Ordering::Relaxed);
        // NFM band-search tile over noise-only IQ with one displayed peak.
        let device = Arc::new(NoisePeakFakeDevice::new(
            10_000_000,
            65_536,
            8,
            &[(2_600_000.0, 24.0)],
        ));
        let engine = make_engine(device, wfm_profile(8.5, 100, 300, 10)).await;
        let eng = engine.clone();
        let tile = BandSearchTile {
            freq: 145_500_000,
            mode: "nfm".into(),
            name: Some("Band".into()),
        };
        let started = Instant::now();
        let task = tokio::spawn(async move {
            scan_band_search(&eng, &tile, false, Some(0.6)).await
        });
        let mut saw_candidate = false;
        let deadline = Instant::now() + Duration::from_secs(4);
        while Instant::now() < deadline && !saw_candidate {
            let snap = engine.snapshot().await;
            if let Some(active) = snap["active_channels"].as_array() {
                for ch in active {
                    if ch["state"] == "candidate" {
                        assert_eq!(ch["kind"], json!("peak"));
                        let spectral = ch["spectral_snr"].as_f64().expect("spectral_snr");
                        assert!(spectral >= 8.5, "candidate below squelch: {ch}");
                        saw_candidate = true;
                    }
                }
            }
            tokio::time::sleep(Duration::from_millis(3)).await;
        }
        assert!(saw_candidate, "no band_search candidate observed");
        let joined = tokio::time::timeout(Duration::from_secs(4), task)
            .await
            .expect("band_search visit was held by unconfirmed candidates")
            .expect("join failed");
        joined.unwrap();
        let elapsed = started.elapsed().as_secs_f64();
        assert!(
            elapsed < 2.0,
            "band_search visit took {elapsed:.2}s with only unconfirmed candidates"
        );
        assert_eq!(engine.storage.count(), 0);
        assert_eq!(engine.snapshot().await["active_channels"], json!([]));
        reset_defaults();
    }

    #[tokio::test]
    async fn scan_loop_rotates_tiles_when_candidates_never_confirm() {
        let _guard = TEST_LOCK.lock().await;
        ensure_config();
        reset_defaults();
        let cfg = config::global();
        cfg.wideband_scan_channels.store(2, Ordering::Relaxed);
        cfg.wideband_scan_dwell_ms.store(50, Ordering::Relaxed);
        cfg.wideband_peak_scan.store(true, Ordering::Relaxed);
        cfg.wideband_peak_observe_ms.store(100, Ordering::Relaxed);
        // 2.4 MHz span, 84 % tile = 2.016 MHz: two tuning tiles, each with two
        // profile entries 200 kHz apart. The panorama always shows peaks at
        // ±100 kHz from the LO, but the audio is pure noise, so candidates
        // never confirm and no recording is ever stored.
        let device = Arc::new(NoisePeakFakeDevice::new(
            SR as u64,
            32_768,
            15,
            &[(-100_000.0, 24.0), (100_000.0, 22.0)],
        ));
        let entry = |freq: u64, name: &str| ScanEntry {
            kind: "freq".into(),
            freq: Some(freq),
            start: None,
            end: None,
            step: 12_500,
            mode: "wfm".into(),
            name: Some(name.into()),
            enabled: true,
            band_search: false,
        };
        let profile = ScanProfile {
            name: "rotate".into(),
            entries: vec![
                entry(145_000_000, "A1"),
                entry(145_200_000, "A2"),
                entry(160_000_000, "B1"),
                entry(160_200_000, "B2"),
            ],
            ignored_freqs: Vec::new(),
            squelch_db: 8.5,
            min_signal_ms: 100,
            hang_ms: 300,
            settle_ms: 0,
            measure_ms: 20,
            max_record_seconds: 10,
        };
        let engine = make_engine(device, profile).await;
        engine.start(false).await;
        let deadline = Instant::now() + Duration::from_secs(12);
        let mut seen: HashSet<u64> = HashSet::new();
        let mut saw_candidate = false;
        while Instant::now() < deadline && seen.len() < 2 {
            let snap = engine.snapshot().await;
            if let Some(tile) = snap["scan_tile"].as_object() {
                if let Some(center) = tile["center_hz"].as_u64() {
                    seen.insert(center);
                }
            }
            if let Some(active) = snap["active_channels"].as_array() {
                if active.iter().any(|ch| ch["state"] == "candidate") {
                    saw_candidate = true;
                }
            }
            tokio::time::sleep(Duration::from_millis(20)).await;
        }
        engine.stop().await;
        let mut centers: Vec<u64> = seen.into_iter().collect();
        centers.sort();
        assert!(saw_candidate, "expected candidates on the first tile");
        assert_eq!(
            centers,
            vec![145_100_000, 160_100_000],
            "scanner did not move on to the second tile when candidates never confirmed"
        );
        assert_eq!(
            engine.storage.count(),
            0,
            "noise candidates must not be recorded"
        );
        reset_defaults();
    }

    // -- SNR <-> displayed peak height consistency ---------------------------

    /// Band-limited multi-tone ("WFM-like") signal: `tones` carriers spread
    /// uniformly over `center_offset_hz ± half_bw_hz` with total power
    /// `total_power`, plus white noise (sigma 0.008 per component).
    fn wfm_like_band_iq(
        n: usize,
        sr: f64,
        center_offset_hz: f64,
        half_bw_hz: f64,
        tones: usize,
        total_power: f64,
    ) -> Vec<Complex32> {
        let mut rng = StdRng::seed_from_u64(77);
        let amp = (2.0 * total_power / tones as f64).sqrt();
        let freqs: Vec<f64> = (0..tones)
            .map(|_| center_offset_hz + rng.gen_range(-half_bw_hz..half_bw_hz))
            .collect();
        let phases: Vec<f64> = (0..tones).map(|_| rng.gen_range(0.0..TWO_PI)).collect();
        let mut iq = Vec::with_capacity(n);
        for i in 0..n {
            let t = i as f64 / sr;
            let mut re = 0.0f64;
            let mut im = 0.0f64;
            for (f, p) in freqs.iter().zip(phases.iter()) {
                let ph = TWO_PI * f * t + p;
                re += amp * ph.cos();
                im += amp * ph.sin();
            }
            re += 0.008 * fast_normal(&mut rng);
            im += 0.008 * fast_normal(&mut rng);
            iq.push(Complex32::new(re as f32, im as f32));
        }
        iq
    }

    #[test]
    fn displayed_peak_height_matches_candidate_score_and_squelch() {
        let sr = 40_000_000.0f64;
        let center = 100_000_000u64;
        let n = 262_144usize;
        let byte_step = (SPECTRUM_HI_DB - SPECTRUM_LO_DB) / 255.0;
        let items = |freq: u64, mode: &str, bw: f64| {
            vec![(freq, mode.to_string(), None, bw)]
        };

        // Case 1 (NFM on a wide 512-bin display): the visible peak height is
        // tiny while the OLD channel-integrated score over 12.5 kHz would
        // comfortably pass squelch 8.5 -> must NOT become a candidate.
        let freq = center + 1_000_000;
        let iq = tone_iq(n, sr, &[(1_000_000.0, 0.0008)]);
        let pano = displayed_panorama(&iq, 512);
        let (visible, _) =
            displayed_channel_peak_db(&pano, center, sr, freq, 12_500.0).expect("visible");
        let legacy = legacy_integrated_snr_db(&iq, center, sr, freq, 12_500.0);
        assert!(
            legacy > 8.5,
            "legacy integrated channel SNR should have passed: {legacy:.2} dB"
        );
        assert!(
            visible < 8.5,
            "visible peak height must be below squelch 8.5: {visible:.2} dB"
        );
        assert!(
            legacy > visible + 3.0,
            "expected large integrated-vs-visible mismatch: legacy {legacy:.2}, visible {visible:.2}"
        );
        assert!(
            spectrum_channel_scores(&pano, center, sr, &items(freq, "nfm", 12_500.0), 8.5)
                .is_empty(),
            "below-threshold visible peak must not be selected"
        );

        // Case 2: same carrier raised above the visible threshold -> selected,
        // and spectral_snr equals the visible peak height on the panorama.
        let iq = tone_iq(n, sr, &[(1_000_000.0, 0.005)]);
        let pano = displayed_panorama(&iq, 512);
        let (visible, bin) =
            displayed_channel_peak_db(&pano, center, sr, freq, 12_500.0).expect("visible");
        assert!(visible > 8.5, "strong carrier visible height {visible:.2}");
        // Cross-check the height directly from the plotted byte.
        let n_bins = pano.len();
        assert_eq!(
            spectrum_byte_to_db(pano[bin]),
            visible,
            "score must decode the plotted byte"
        );
        assert!(n_bins == 512);
        let scored = spectrum_channel_scores(&pano, center, sr, &items(freq, "nfm", 12_500.0), 8.5);
        assert_eq!(scored.len(), 1, "strong visible peak must be selected");
        assert_eq!(scored[0].1 .0, freq);
        assert!(
            (scored[0].0 - visible).abs() <= byte_step + 1e-9,
            "spectral_snr {:.3} must equal visible peak height {:.3}",
            scored[0].0,
            visible
        );
        // Threshold comparison is against the same visible height.
        assert!(
            spectrum_channel_scores(
                &pano,
                center,
                sr,
                &items(freq, "nfm", 12_500.0),
                visible + byte_step * 0.5,
            )
            .is_empty()
        );
        assert_eq!(
            spectrum_channel_scores(&pano, center, sr, &items(freq, "nfm", 12_500.0), visible)
                .len(),
            1
        );

        // Case 3 (WFM-like wide signal on a coarse 256-bin display): the
        // display bin's noise bandwidth exceeds the occupied band, so the
        // visible peak is lower than the old channel-integrated score. Tune
        // the power so the old score passes and the visible peak does not.
        let wfm_bins = 256usize;
        let make_wfm = |power: f64| wfm_like_band_iq(n, sr, 2_000_000.0, 95_000.0, 96, power);
        let freq3 = center + 2_000_000;
        let iq = make_wfm(1.4e-6);
        let pano = displayed_panorama(&iq, wfm_bins);
        let (visible, _) =
            displayed_channel_peak_db(&pano, center, sr, freq3, 200_000.0).expect("visible");
        let legacy = legacy_integrated_snr_db(&iq, center, sr, freq3, 200_000.0);
        assert!(
            legacy > visible + 0.2,
            "WFM-like: legacy integrated {legacy:.2} should exceed visible {visible:.2}"
        );
        let squelch = (legacy + visible) / 2.0;
        assert!(
            spectrum_channel_scores(
                &pano,
                center,
                sr,
                &items(freq3, "wfm", 200_000.0),
                squelch,
            )
            .is_empty(),
            "WFM-like peak below the threshold line must not be selected (legacy {legacy:.2}, visible {visible:.2}, squelch {squelch:.2})"
        );
        // Double amplitude (+6 dB): visible peak now clears the threshold and
        // the returned score equals the displayed height.
        let iq = make_wfm(1.4e-6 * 4.0);
        let pano = displayed_panorama(&iq, wfm_bins);
        let (visible2, _) =
            displayed_channel_peak_db(&pano, center, sr, freq3, 200_000.0).expect("visible");
        assert!(visible2 > squelch + 2.0, "strong WFM-like visible height {visible2:.2}");
        let scored =
            spectrum_channel_scores(&pano, center, sr, &items(freq3, "wfm", 200_000.0), squelch);
        assert_eq!(scored.len(), 1);
        assert!(
            (scored[0].0 - visible2).abs() <= byte_step + 1e-9,
            "spectral_snr {:.3} must equal visible peak height {:.3}",
            scored[0].0,
            visible2
        );
    }

    #[tokio::test]
    async fn spectrum_channel_scores_nearest_peak_option() {
        let _guard = TEST_LOCK.lock().await;
        ensure_config();
        reset_defaults();
        let cfg = config::global();
        let sr = 50_000_000.0;
        let center = 108_000_000u64;
        // 512 bins over 50 MHz: bin 85 centre = 91_300_781.25 Hz.
        let mut spec = vec![64u8; 512];
        spec[85] = 119;
        let items: Vec<(u64, String, Option<String>, f64)> = (0..25)
            .map(|k| {
                (
                    91_162_500u64 + k * 12_500,
                    "wfm".to_string(),
                    None,
                    200_000.0,
                )
            })
            .collect();
        // Legacy mode: every profile point seeing the peak is scored and the
        // lowest frequency wins the tie.
        cfg.wideband_nearest_peak.store(false, Ordering::Relaxed);
        let legacy = spectrum_channel_scores(&spec, center, sr, &items, 2.5);
        assert!(legacy.len() > 10, "legacy scores all plateau points");
        assert_eq!(legacy[0].1 .0, 91_162_500);
        // Nearest-peak mode: one candidate per visible peak, at the profile
        // frequency closest to the peak centre (91.300 MHz, not 91.1625).
        cfg.wideband_nearest_peak.store(true, Ordering::Relaxed);
        let nearest = spectrum_channel_scores(&spec, center, sr, &items, 2.5);
        assert_eq!(nearest.len(), 1, "nearest mode: {nearest:?}");
        assert_eq!(nearest[0].1 .0, 91_300_000);
        assert!((nearest[0].0 - spectrum_byte_to_db(119)).abs() < 1e-9);
        reset_defaults();
    }

    #[test]
    fn displayed_peak_helper_maps_frequency_to_plotted_bins() {
        ensure_config();
        // 512 bins over 40 MHz = 78.125 kHz/bin; bin 256 is the LO center.
        let sr = 40_000_000.0;
        let center = 100_000_000u64;
        // Display scale: byte 0 = -10 dB, byte 255 = +30 dB, so the 0 dB
        // noise baseline is byte ~64 and +25 dB is byte ~223.
        let mut spec = vec![64u8; 512];
        assert!((spectrum_byte_to_db(64) - 0.0).abs() < 0.2);
        assert!((spectrum_byte_to_db(255) - SPECTRUM_HI_DB).abs() < 1e-9);
        assert!((spectrum_byte_to_db(0) - SPECTRUM_LO_DB).abs() < 1e-9);
        // Put a +25 dB peak at +2 MHz (bin 256 + 25.6 -> nearest 282).
        let peak_bin = display_bin_for_hz(center, sr, 512, 102_000_000.0).unwrap() as usize;
        assert_eq!(peak_bin, 282);
        spec[peak_bin] = 223; // ~24.98 dB
        let (height, bin) =
            displayed_channel_peak_db(&spec, center, sr, 102_000_000, 12_500.0).unwrap();
        assert_eq!(bin, peak_bin);
        assert!((height - spectrum_byte_to_db(223)).abs() < 1e-9);
        // A signal sitting between two bins is measured by the tallest
        // plotted neighbour inside the ±1 bin window (0.5 bin = 39 kHz off).
        let between = 101_961_000u64; // ~0.5 bin below the peak bin center
        let (near, _) = displayed_channel_peak_db(&spec, center, sr, between, 12_500.0).unwrap();
        assert!((near - spectrum_byte_to_db(223)).abs() < 1e-9);
        // Out-of-span frequencies are rejected.
        assert!(displayed_channel_peak_db(&spec, center, sr, center + 20_000_000, 12_500.0).is_none());
        // Silent baseline never clears a positive threshold.
        assert!(spectrum_channel_scores(
            &vec![64u8; 512],
            center,
            sr,
            &[(center + 1_000_000, "nfm".into(), None, 12_500.0)],
            0.5,
        )
        .is_empty());
    }

    #[tokio::test]
    async fn band_search_falls_back_to_single_channel_without_wideband_source() {
        let _guard = TEST_LOCK.lock().await;
        ensure_config();
        reset_defaults();
        let device = Arc::new(ContinuousFakeDevice::new("mock", 5));
        let mut profile = wfm_profile(8.5, 100, 300, 1);
        profile.entries = vec![band_entry(145_500_000, "wfm", Some("Band"), true)];
        let engine = make_engine(device, profile).await;
        engine.start(false).await;
        let mut scanning = false;
        for _ in 0..100 {
            if engine.snapshot().await["state"] == json!("scanning") {
                scanning = true;
                break;
            }
            tokio::time::sleep(Duration::from_millis(20)).await;
        }
        assert!(scanning, "fallback band_search entry did not enter scanning state");
        tokio::time::sleep(Duration::from_millis(150)).await;
        engine.stop().await;
        assert_eq!(engine.storage.count(), 0);
        assert_eq!(engine.snapshot().await["state"], json!("idle"));
        reset_defaults();
    }
}

#[cfg(test)]
mod tile_percent_tests {
    use super::*;

    #[test]
    fn tile_width_percent_of_span() {
        // legacy auto (0): 84 % of span capped at 16.8 MHz
        assert!((tile_width_for(50_000_000.0, 0.0) - 16_800_000.0).abs() < 1.0);
        assert!((tile_width_for(20_000_000.0, 0.0) - 16_800_000.0).abs() < 1.0);
        assert!((tile_width_for(2_400_000.0, 0.0) - 2_016_000.0).abs() < 1.0);
        // explicit percent of the CURRENT span
        assert!((tile_width_for(50_000_000.0, 84.0) - 42_000_000.0).abs() < 1.0);
        assert!((tile_width_for(20_000_000.0, 84.0) - 16_800_000.0).abs() < 1.0);
        assert!((tile_width_for(50_000_000.0, 92.0) - 46_000_000.0).abs() < 1.0);
        assert!((tile_width_for(50_000_000.0, 100.0) - 50_000_000.0).abs() < 1.0);
        assert!((tile_width_for(50_000_000.0, 33.6) - 16_800_000.0).abs() < 1.0);
    }
}
