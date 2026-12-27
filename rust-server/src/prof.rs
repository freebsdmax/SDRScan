// SPDX-License-Identifier: GPL-3.0-or-later
//! Env-gated, zero-cost-when-off DSP stage profiler (`SDRSCAN_PROFILE=1`).
//!
//! Accumulates wall time spent in hot-path stages (USB conversion, fast
//! decimator, channel FIR, audio demod, spectrum) and prints a per-second
//! summary to stderr every couple of seconds.  When the env var is unset
//! every probe is a single relaxed atomic load and returns.
use std::sync::atomic::{AtomicBool, AtomicU64, Ordering};
use std::sync::{Mutex, OnceLock};
use std::time::{Duration, Instant};

pub const FOBOS_READ: usize = 0;
pub const FOBOS_COPY: usize = 1;
pub const FOBOS_CONVERT: usize = 2;
pub const FOBOS_CU8: usize = 3;
pub const FOBOS_DEMOD: usize = 4;
pub const FOBOS_SPECTRUM: usize = 5;
pub const FOBOS_FASTDECIM: usize = 6;
pub const FOBOS_FIR: usize = 7;
pub const FOBOS_DEMOD_REST: usize = 8;
pub const WB_DEMOD: usize = 9;
pub const WB_FASTDECIM: usize = 10;
pub const WB_FIR: usize = 11;
pub const N: usize = 12;

const NAMES: [&str; N] = [
    "fobos_read",
    "fobos_copy",
    "fobos_convert",
    "fobos_cu8",
    "fobos_demod",
    "fobos_spectrum",
    "fobos_fastdecim",
    "fobos_fir",
    "fobos_demod_rest",
    "wb_channel_demod",
    "wb_fastdecim",
    "wb_fir",
];

static ENABLED: AtomicBool = AtomicBool::new(false);
static INIT: OnceLock<()> = OnceLock::new();
static NANOS: [AtomicU64; N] = [
    AtomicU64::new(0),
    AtomicU64::new(0),
    AtomicU64::new(0),
    AtomicU64::new(0),
    AtomicU64::new(0),
    AtomicU64::new(0),
    AtomicU64::new(0),
    AtomicU64::new(0),
    AtomicU64::new(0),
    AtomicU64::new(0),
    AtomicU64::new(0),
    AtomicU64::new(0),
];
static CALLS: [AtomicU64; N] = [
    AtomicU64::new(0),
    AtomicU64::new(0),
    AtomicU64::new(0),
    AtomicU64::new(0),
    AtomicU64::new(0),
    AtomicU64::new(0),
    AtomicU64::new(0),
    AtomicU64::new(0),
    AtomicU64::new(0),
    AtomicU64::new(0),
    AtomicU64::new(0),
    AtomicU64::new(0),
];
static LAST_DUMP: Mutex<Option<Instant>> = Mutex::new(None);

#[inline]
pub fn enabled() -> bool {
    if !INIT.get().is_some() {
        let on = std::env::var("SDRSCAN_PROFILE")
            .map(|v| {
                let v = v.trim().to_ascii_lowercase();
                !v.is_empty() && v != "0" && v != "false" && v != "off"
            })
            .unwrap_or(false);
        ENABLED.store(on, Ordering::Relaxed);
        let _ = INIT.set(());
    }
    ENABLED.load(Ordering::Relaxed)
}

#[inline]
pub fn add(slot: usize, dur: Duration) {
    if !enabled() {
        return;
    }
    NANOS[slot].fetch_add(dur.as_nanos() as u64, Ordering::Relaxed);
    CALLS[slot].fetch_add(1, Ordering::Relaxed);
    dump_due();
}

#[inline]
pub fn count(slot: usize) {
    if !enabled() {
        return;
    }
    CALLS[slot].fetch_add(1, Ordering::Relaxed);
    dump_due();
}

/// Print accumulated stage rates since the previous dump (every ~2.5 s).
pub fn dump_due() {
    let mut guard = match LAST_DUMP.try_lock() {
        Ok(g) => g,
        Err(_) => return,
    };
    let now = Instant::now();
    let elapsed = match *guard {
        Some(prev) => now.saturating_duration_since(prev),
        None => {
            *guard = Some(now);
            return;
        }
    };
    if elapsed < Duration::from_millis(2500) {
        return;
    }
    *guard = Some(now);
    let secs = elapsed.as_secs_f64();
    let mut line = format!("[prof] {}s:", (secs * 10.0).round() / 10.0);
    for i in 0..N {
        let ns = NANOS[i].swap(0, Ordering::Relaxed);
        let calls = CALLS[i].swap(0, Ordering::Relaxed);
        if calls == 0 {
            continue;
        }
        let ms_per_s = ns as f64 / 1e6 / secs;
        let calls_per_s = calls as f64 / secs;
        let us_per_call = (ns as f64 / 1e3) / calls.max(1) as f64;
        line.push_str(&format!(
            " {}={:.1}ms/s({:.1}/s,{:.0}us)",
            NAMES[i], ms_per_s, calls_per_s, us_per_call
        ));
    }
    eprintln!("{line}");
}

/// Convenience guard for measuring a block.
pub struct Timer(usize, Instant);

impl Timer {
    #[inline]
    pub fn start(slot: usize) -> Self {
        Self(slot, Instant::now())
    }
}

impl Drop for Timer {
    #[inline]
    fn drop(&mut self) {
        add(self.0, self.1.elapsed());
    }
}
