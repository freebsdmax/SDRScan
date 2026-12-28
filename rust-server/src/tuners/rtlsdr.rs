// SPDX-License-Identifier: GPL-3.0-or-later
//! Direct RTL-SDR backend through librtlsdr (no rtl_tcp helper process).
//! Port of tuners/rtlsdr.py.
//!
//! The Windows distribution bundles `librtlsdr.dll` (plus its libusb and
//! libwinpthread dependencies) under `vendor/windows-rtlsdr`; Linux uses
//! `librtlsdr.so` when installed.  The library is loaded dynamically with
//! `libloading`, its async callback streams raw cu8 IQ into a bounded ring
//! buffer, and the shared `Dsp` from `rtltcp.rs` performs decimation, channel
//! filtering, demodulation and the Welch panorama.
#![allow(dead_code)]
use super::base::{
    parse_option_bool, parse_option_i64, AudioChunk, SdrDevice,
};
use serde_json::{json, Value};
use super::rtltcp::Dsp;
use crate::models::SdrInfo;
use async_trait::async_trait;
use libloading::Library;
use std::collections::HashSet;
use std::env;
use std::ffi::{c_char, c_int, c_void, CStr};
use std::path::{Path, PathBuf};
use std::ptr;
use std::sync::atomic::{AtomicBool, AtomicU64, AtomicUsize, Ordering};
use std::sync::{Arc, Mutex};
use std::thread::JoinHandle;
use std::time::Duration;
use tokio::sync::Notify;

pub const RTL_MAX_RATE: u32 = 3_200_000;
pub const RTL_MIN_RATE: u32 = 240_000;
pub const RTL_MIN_FREQ: u64 = 24_000_000;
pub const RTL_MAX_FREQ: u64 = 1_766_000_000;
const RTL_DEFAULT_RATE: u32 = 2_400_000;

fn tuner_name(id: i32) -> String {
    match id {
        0 => "Unknown",
        1 => "E4000",
        2 => "FC0012",
        3 => "FC0013",
        4 => "FC2580",
        5 => "R820T",
        6 => "R828D",
        other => return format!("Tuner {other}"),
    }
    .to_string()
}

// ---------------------------------------------------------------------------
// librtlsdr C ABI
// ---------------------------------------------------------------------------

type RtlSdrReadCb = unsafe extern "C" fn(*mut u8, u32, *mut c_void);

type FnGetDeviceCount = unsafe extern "C" fn() -> u32;
type FnGetDeviceName = unsafe extern "C" fn(u32) -> *const c_char;
type FnGetDeviceUsbStrings =
    unsafe extern "C" fn(u32, *mut c_char, *mut c_char, *mut c_char) -> c_int;
type FnOpen = unsafe extern "C" fn(*mut *mut c_void, u32) -> c_int;
type FnClose = unsafe extern "C" fn(*mut c_void) -> c_int;
type FnSetSampleRate = unsafe extern "C" fn(*mut c_void, u32) -> c_int;
type FnGetSampleRate = unsafe extern "C" fn(*mut c_void) -> u32;
type FnSetCenterFreq = unsafe extern "C" fn(*mut c_void, u32) -> c_int;
type FnGetCenterFreq = unsafe extern "C" fn(*mut c_void) -> u32;
type FnSetTunerGainMode = unsafe extern "C" fn(*mut c_void, c_int) -> c_int;
type FnSetTunerGain = unsafe extern "C" fn(*mut c_void, c_int) -> c_int;
type FnGetTunerGain = unsafe extern "C" fn(*mut c_void) -> c_int;
type FnGetTunerGains = unsafe extern "C" fn(*mut c_void, *mut c_int) -> c_int;
type FnSetFreqCorrection = unsafe extern "C" fn(*mut c_void, c_int) -> c_int;
type FnGetTunerType = unsafe extern "C" fn(*mut c_void) -> c_int;
type FnSetAgcMode = unsafe extern "C" fn(*mut c_void, c_int) -> c_int;
type FnSetOffsetTuning = unsafe extern "C" fn(*mut c_void, c_int) -> c_int;
type FnResetBuffer = unsafe extern "C" fn(*mut c_void) -> c_int;
type FnReadAsync = unsafe extern "C" fn(*mut c_void, RtlSdrReadCb, *mut c_void, u32, u32) -> c_int;
type FnCancelAsync = unsafe extern "C" fn(*mut c_void) -> c_int;
type FnSetTestmode = unsafe extern "C" fn(*mut c_void, c_int) -> c_int;
type FnSetBiasTee = unsafe extern "C" fn(*mut c_void, c_int) -> c_int;
type FnSetDirectSampling = unsafe extern "C" fn(*mut c_void, c_int) -> c_int;

/// Loaded `librtlsdr` plus its function table.
// Field order matters: `_library` is dropped before `_deps`.
#[allow(dead_code)]
struct RtlLib {
    path: String,
    _library: Library,
    _deps: Vec<Library>,
    get_device_count: FnGetDeviceCount,
    get_device_name: FnGetDeviceName,
    get_device_usb_strings: Option<FnGetDeviceUsbStrings>,
    open: FnOpen,
    close: FnClose,
    set_sample_rate: FnSetSampleRate,
    get_sample_rate: Option<FnGetSampleRate>,
    set_center_freq: FnSetCenterFreq,
    get_center_freq: Option<FnGetCenterFreq>,
    set_tuner_gain_mode: FnSetTunerGainMode,
    set_tuner_gain: FnSetTunerGain,
    get_tuner_gain: Option<FnGetTunerGain>,
    get_tuner_gains: FnGetTunerGains,
    set_freq_correction: FnSetFreqCorrection,
    get_tuner_type: Option<FnGetTunerType>,
    set_agc_mode: Option<FnSetAgcMode>,
    set_bias_tee: Option<FnSetBiasTee>,
    set_direct_sampling: Option<FnSetDirectSampling>,
    set_offset_tuning: Option<FnSetOffsetTuning>,
    reset_buffer: FnResetBuffer,
    read_async: FnReadAsync,
    cancel_async: FnCancelAsync,
    set_testmode: Option<FnSetTestmode>,
}

// Function pointers and the loaded module are safe to share between threads.
unsafe impl Send for RtlLib {}
unsafe impl Sync for RtlLib {}

/// Wrapper making a raw librtlsdr handle storable inside `Send + Sync` state.
#[derive(Clone, Copy)]
struct SendPtr(*mut c_void);
unsafe impl Send for SendPtr {}
unsafe impl Sync for SendPtr {}

fn open_dll(path: &Path) -> Result<Library, String> {
    #[cfg(windows)]
    {
        use libloading::os::windows::{Library as WinLibrary, LOAD_WITH_ALTERED_SEARCH_PATH};
        // LOAD_WITH_ALTERED_SEARCH_PATH makes the DLL's own directory the
        // first place Windows looks for its dependent DLLs (only for
        // fully-qualified paths; bare names use the default search order).
        let flags = if path.is_absolute() { LOAD_WITH_ALTERED_SEARCH_PATH } else { 0 };
        match unsafe { WinLibrary::load_with_flags(path, flags) } {
            Ok(lib) => Ok(Library::from(lib)),
            Err(e) => Err(e.to_string()),
        }
    }
    #[cfg(not(windows))]
    {
        match unsafe { Library::new(path) } {
            Ok(lib) => Ok(lib),
            Err(e) => Err(e.to_string()),
        }
    }
}

#[cfg(windows)]
const DEP_NAMES: &[&str] = &["libwinpthread-1.dll", "libusb-1.0.dll", "libgcc_s_seh-1.dll"];

/// Load one candidate DLL; on Windows, if it fails because a sibling
/// dependency (`libusb-1.0.dll`, `libwinpthread-1.dll`) is not on PATH,
/// preload those from the DLL's own directory and retry once.
fn load_library_with_deps(path: &Path) -> Result<(Library, Vec<Library>), String> {
    let first_err = match open_dll(path) {
        Ok(lib) => return Ok((lib, Vec::new())),
        Err(e) => e,
    };
    #[cfg(windows)]
    {
        let mut deps: Vec<Library> = Vec::new();
        if let Some(dir) = path.parent().filter(|p| !p.as_os_str().is_empty()) {
            for name in DEP_NAMES {
                let cand = dir.join(name);
                if cand.is_file() {
                    if let Ok(dep) = open_dll(&cand) {
                        deps.push(dep);
                    }
                }
            }
        }
        if !deps.is_empty() {
            if let Ok(lib) = open_dll(path) {
                return Ok((lib, deps));
            }
        }
        Err(first_err)
    }
    #[cfg(not(windows))]
    {
        Err(first_err)
    }
}

impl RtlLib {
    fn load(path: &Path) -> Result<Arc<Self>, String> {
        let (lib, deps) = load_library_with_deps(path)?;
        macro_rules! req {
            ($name:literal, $ty:ty) => {{
                let sym = unsafe {
                    lib.get::<$ty>(concat!($name, "\0").as_bytes())
                }
                .map_err(|e| format!("symbol {}: {}", $name, e))?;
                *sym
            }};
        }
        macro_rules! opt {
            ($name:literal, $ty:ty) => {{
                unsafe { lib.get::<$ty>(concat!($name, "\0").as_bytes()) }
                    .ok()
                    .map(|s| *s)
            }};
        }
        let get_device_count: FnGetDeviceCount = req!("rtlsdr_get_device_count", FnGetDeviceCount);
        let get_device_name: FnGetDeviceName = req!("rtlsdr_get_device_name", FnGetDeviceName);
        let get_device_usb_strings: Option<FnGetDeviceUsbStrings> =
            opt!("rtlsdr_get_device_usb_strings", FnGetDeviceUsbStrings);
        let open: FnOpen = req!("rtlsdr_open", FnOpen);
        let close: FnClose = req!("rtlsdr_close", FnClose);
        let set_sample_rate: FnSetSampleRate = req!("rtlsdr_set_sample_rate", FnSetSampleRate);
        let get_sample_rate: Option<FnGetSampleRate> =
            opt!("rtlsdr_get_sample_rate", FnGetSampleRate);
        let set_center_freq: FnSetCenterFreq = req!("rtlsdr_set_center_freq", FnSetCenterFreq);
        let get_center_freq: Option<FnGetCenterFreq> =
            opt!("rtlsdr_get_center_freq", FnGetCenterFreq);
        let set_tuner_gain_mode: FnSetTunerGainMode =
            req!("rtlsdr_set_tuner_gain_mode", FnSetTunerGainMode);
        let set_tuner_gain: FnSetTunerGain = req!("rtlsdr_set_tuner_gain", FnSetTunerGain);
        let get_tuner_gain: Option<FnGetTunerGain> = opt!("rtlsdr_get_tuner_gain", FnGetTunerGain);
        let get_tuner_gains: FnGetTunerGains = req!("rtlsdr_get_tuner_gains", FnGetTunerGains);
        let set_freq_correction: FnSetFreqCorrection =
            req!("rtlsdr_set_freq_correction", FnSetFreqCorrection);
        let get_tuner_type: Option<FnGetTunerType> = opt!("rtlsdr_get_tuner_type", FnGetTunerType);
        let set_agc_mode: Option<FnSetAgcMode> = opt!("rtlsdr_set_agc_mode", FnSetAgcMode);
        let set_bias_tee: Option<FnSetBiasTee> = opt!("rtlsdr_set_bias_tee", FnSetBiasTee);
        let set_direct_sampling: Option<FnSetDirectSampling> =
            opt!("rtlsdr_set_direct_sampling", FnSetDirectSampling);
        let set_offset_tuning: Option<FnSetOffsetTuning> =
            opt!("rtlsdr_set_offset_tuning", FnSetOffsetTuning);
        let reset_buffer: FnResetBuffer = req!("rtlsdr_reset_buffer", FnResetBuffer);
        let read_async: FnReadAsync = req!("rtlsdr_read_async", FnReadAsync);
        let cancel_async: FnCancelAsync = req!("rtlsdr_cancel_async", FnCancelAsync);
        let set_testmode: Option<FnSetTestmode> = opt!("rtlsdr_set_testmode", FnSetTestmode);
        Ok(Arc::new(Self {
            path: path.to_string_lossy().into_owned(),
            _library: lib,
            _deps: deps,
            get_device_count,
            get_device_name,
            get_device_usb_strings,
            open,
            close,
            set_sample_rate,
            get_sample_rate,
            set_center_freq,
            get_center_freq,
            set_tuner_gain_mode,
            set_tuner_gain,
            get_tuner_gain,
            get_tuner_gains,
            set_freq_correction,
            get_tuner_type,
            set_agc_mode,
            set_bias_tee,
            set_direct_sampling,
            set_offset_tuning,
            reset_buffer,
            read_async,
            cancel_async,
            set_testmode,
        }))
    }
}

// ---------------------------------------------------------------------------
// Library discovery / global cache
// ---------------------------------------------------------------------------

#[derive(Default)]
struct LibCache {
    loaded: Option<Arc<RtlLib>>,
    path: String,
    failed: bool,
}

static LIB_CACHE: Mutex<Option<LibCache>> = Mutex::new(None);

fn candidate_names() -> &'static [&'static str] {
    #[cfg(windows)]
    {
        &["librtlsdr.dll", "rtlsdr.dll"]
    }
    #[cfg(not(windows))]
    {
        &["librtlsdr.so.2", "librtlsdr.so", "librtlsdr.so.0"]
    }
}

fn push_unique(out: &mut Vec<PathBuf>, seen: &mut HashSet<String>, p: PathBuf) {
    if p.as_os_str().is_empty() {
        return;
    }
    let key = p.to_string_lossy().to_lowercase();
    if seen.insert(key) {
        out.push(p);
    }
}

/// Candidate librtlsdr locations in priority order, mirroring
/// `tuners/rtlsdr.py:_candidate_libraries` plus SDRSCAN_HOME, PATH and the
/// compiled-in repo vendor directory.
fn candidate_libraries() -> Vec<PathBuf> {
    let mut out: Vec<PathBuf> = Vec::new();
    let mut seen: HashSet<String> = HashSet::new();
    if let Ok(raw) = env::var("SDRSCAN_RTL_DLL") {
        let text = raw.trim();
        if !text.is_empty() {
            push_unique(&mut out, &mut seen, PathBuf::from(text));
        }
    }
    let names = candidate_names();

    let mut roots: Vec<PathBuf> = Vec::new();
    let mut root_seen: HashSet<String> = HashSet::new();

    // Executable directory and its ancestors (covers target/release -> repo).
    if let Ok(exe) = env::current_exe() {
        if let Some(mut dir) = exe.parent().map(|p| p.to_path_buf()) {
            for _ in 0..5 {
                push_unique(&mut roots, &mut root_seen, dir.clone());
                match dir.parent() {
                    Some(parent) => dir = parent.to_path_buf(),
                    None => break,
                }
            }
        }
    }
    // Working directory and a few ancestors.
    if let Ok(cwd) = env::current_dir() {
        let mut dir = Some(cwd);
        for _ in 0..3 {
            let Some(d) = dir else { break };
            push_unique(&mut roots, &mut root_seen, d.clone());
            dir = d.parent().map(|p| p.to_path_buf());
        }
    }
    // SDRSCAN_HOME (and its vendor dirs).
    if let Ok(home) = env::var("SDRSCAN_HOME") {
        let text = home.trim();
        if !text.is_empty() {
            let dir = PathBuf::from(text);
            push_unique(&mut roots, &mut root_seen, dir.clone());
            push_unique(&mut roots, &mut root_seen, dir.join("vendor").join("windows-rtlsdr"));
            push_unique(&mut roots, &mut root_seen, dir.join("windows-rtlsdr"));
        }
    }
    // Compile-time crate directory: <repo>/rust-server -> <repo>/vendor/...
    let manifest = PathBuf::from(env!("CARGO_MANIFEST_DIR"));
    push_unique(&mut roots, &mut root_seen, manifest.clone());
    if let Some(repo) = manifest.parent() {
        push_unique(&mut roots, &mut root_seen, repo.to_path_buf());
    }
    push_unique(&mut roots, &mut root_seen, manifest.join("vendor").join("windows-rtlsdr"));
    push_unique(&mut roots, &mut root_seen, manifest.join("windows-rtlsdr"));

    for root in &roots {
        for sub in [
            root.clone(),
            root.join("vendor").join("windows-rtlsdr"),
            root.join("windows-rtlsdr"),
        ] {
            for name in names {
                let cand = sub.join(name);
                if cand.is_file() {
                    push_unique(&mut out, &mut seen, cand);
                }
            }
        }
    }
    // PATH entries.
    if let Some(path_var) = env::var_os("PATH") {
        for dir in env::split_paths(&path_var) {
            for name in names {
                let cand = dir.join(name);
                if cand.is_file() {
                    push_unique(&mut out, &mut seen, cand);
                }
            }
        }
    }
    // Bare names: let the platform loader search its default paths.
    for name in names {
        push_unique(&mut out, &mut seen, PathBuf::from(name));
    }
    out
}

fn load_library() -> Option<Arc<RtlLib>> {
    let mut guard = LIB_CACHE.lock().unwrap_or_else(|e| e.into_inner());
    if guard.is_none() {
        *guard = Some(LibCache::default());
    }
    let cache = guard.as_mut().unwrap();
    if let Some(lib) = &cache.loaded {
        return Some(lib.clone());
    }
    if cache.failed {
        return None;
    }
    let mut last_err = String::new();
    for candidate in candidate_libraries() {
        match RtlLib::load(&candidate) {
            Ok(lib) => {
                cache.path = candidate.to_string_lossy().into_owned();
                cache.loaded = Some(lib.clone());
                eprintln!("[rtlsdr] librtlsdr loaded: {}", candidate.display());
                return Some(lib);
            }
            Err(e) => last_err = format!("{}: {}", candidate.display(), e),
        }
    }
    cache.failed = true;
    eprintln!("[rtlsdr] librtlsdr library not found (last error: {last_err})");
    None
}

/// Path of the loaded librtlsdr library ("" when unavailable).
pub fn library_path() -> String {
    load_library().map(|lib| lib.path.clone()).unwrap_or_default()
}

/// True when librtlsdr can be loaded on this machine.
pub fn is_available() -> bool {
    load_library().is_some()
}

/// Number of RTL-SDR dongles visible through librtlsdr (0 if unavailable).
pub fn device_count() -> usize {
    let Some(lib) = load_library() else {
        return 0;
    };
    unsafe { (lib.get_device_count)() as usize }
}

/// One RTL-SDR dongle reported by `rtlsdr_get_device_count` /
/// `rtlsdr_get_device_name` / `rtlsdr_get_device_usb_strings`.
#[derive(Clone, Debug, Default)]
pub struct RtlsdrDeviceInfo {
    pub index: usize,
    pub name: String,
    pub manufact: String,
    pub product: String,
    pub serial: String,
}

fn c_buf_to_string(buf: &[c_char]) -> String {
    let end = buf.iter().position(|&c| c == 0).unwrap_or(buf.len());
    let bytes: Vec<u8> = buf[..end].iter().map(|&c| c as u8).collect();
    String::from_utf8_lossy(&bytes).trim().to_string()
}

fn device_name(lib: &RtlLib, index: usize) -> String {
    let raw = unsafe { (lib.get_device_name)(index as u32) };
    if raw.is_null() {
        return String::new();
    }
    let text = unsafe { CStr::from_ptr(raw) }.to_string_lossy();
    text.trim().trim_end_matches('\0').to_string()
}

/// Enumerate attached RTL-SDR dongles (name + USB strings when available).
pub fn list_devices() -> Vec<RtlsdrDeviceInfo> {
    let Some(lib) = load_library() else {
        return Vec::new();
    };
    let count = unsafe { (lib.get_device_count)() } as usize;
    let mut out = Vec::with_capacity(count);
    for index in 0..count {
        let name = device_name(&lib, index);
        let mut manufact = String::new();
        let mut product = String::new();
        let mut serial = String::new();
        if let Some(usb_strings) = lib.get_device_usb_strings {
            let mut m = [0 as c_char; 256];
            let mut p = [0 as c_char; 256];
            let mut s = [0 as c_char; 256];
            let rc = unsafe {
                usb_strings(index as u32, m.as_mut_ptr(), p.as_mut_ptr(), s.as_mut_ptr())
            };
            if rc == 0 {
                manufact = c_buf_to_string(&m);
                product = c_buf_to_string(&p);
                serial = c_buf_to_string(&s);
            }
        }
        out.push(RtlsdrDeviceInfo { index, name, manufact, product, serial });
    }
    out
}

/// Alias of [`list_devices`] mirroring the Python enumeration helper.
pub fn list_device_strings() -> Vec<RtlsdrDeviceInfo> {
    list_devices()
}

// ---------------------------------------------------------------------------
// Callback -> bounded ring buffer
// ---------------------------------------------------------------------------

struct RingInner {
    buf: Vec<u8>,
    notified: bool,
    failed: Option<String>,
}

struct StreamShared {
    inner: Mutex<RingInner>,
    notify: Notify,
    block_bytes: AtomicUsize,
    closing: AtomicBool,
    opened: AtomicBool,
}

impl StreamShared {
    fn new(block: usize) -> Self {
        Self {
            inner: Mutex::new(RingInner { buf: Vec::new(), notified: false, failed: None }),
            notify: Notify::new(),
            block_bytes: AtomicUsize::new(block.max(1)),
            closing: AtomicBool::new(false),
            opened: AtomicBool::new(false),
        }
    }

    fn lock(&self) -> std::sync::MutexGuard<'_, RingInner> {
        self.inner.lock().unwrap_or_else(|e| e.into_inner())
    }

    fn is_closing(&self) -> bool {
        self.closing.load(Ordering::SeqCst)
    }

    fn set_block(&self, block: usize) {
        self.block_bytes.store(block.max(1), Ordering::Relaxed);
    }

    fn clear_ring(&self) {
        let mut g = self.lock();
        g.buf.clear();
        g.notified = false;
    }

    fn prepare_open(&self, block: usize) {
        self.set_block(block);
        {
            let mut g = self.lock();
            g.buf.clear();
            g.notified = false;
            g.failed = None;
        }
        self.closing.store(false, Ordering::SeqCst);
        self.opened.store(true, Ordering::SeqCst);
    }

    fn begin_close(&self) {
        self.closing.store(true, Ordering::SeqCst);
        self.opened.store(false, Ordering::SeqCst);
        self.notify.notify_waiters();
        self.notify.notify_one();
    }

    fn set_failed(&self, message: String) {
        {
            let mut g = self.lock();
            if g.failed.is_none() {
                g.failed = Some(message);
            }
        }
        self.notify.notify_waiters();
        self.notify.notify_one();
    }

    /// Port of `RtlSdrDevice._on_read`: append callback bytes and keep the
    /// newest `max(block * 8, 262144)` bytes.
    fn push(&self, data: &[u8]) {
        if data.is_empty()
            || self.closing.load(Ordering::SeqCst)
            || !self.opened.load(Ordering::SeqCst)
        {
            return;
        }
        let block = self.block_bytes.load(Ordering::Relaxed).max(1);
        let keep = block.saturating_mul(8).max(262_144);
        let mut wake = false;
        {
            let mut g = self.lock();
            if self.closing.load(Ordering::SeqCst) {
                return;
            }
            g.buf.extend_from_slice(data);
            if g.buf.len() > keep {
                let drop_n = g.buf.len() - keep;
                g.buf.drain(..drop_n);
            }
            if g.buf.len() >= block && !g.notified {
                g.notified = true;
                wake = true;
            }
        }
        if wake {
            self.notify.notify_one();
        }
    }

    /// Port of `RtlSdrDevice._take_block`.
    async fn take_block(&self) -> Result<Vec<u8>, String> {
        loop {
            if self.closing.load(Ordering::SeqCst) {
                return Err("RTL-SDR closed".to_string());
            }
            {
                let g = self.lock();
                if let Some(failed) = &g.failed {
                    return Err(failed.clone());
                }
            }
            if !self.opened.load(Ordering::SeqCst) {
                return Err("RTL-SDR is not open".to_string());
            }
            let block = self.block_bytes.load(Ordering::Relaxed).max(1);
            let got = {
                let mut g = self.lock();
                if g.buf.len() >= block {
                    let out = g.buf[..block].to_vec();
                    g.buf.drain(..block);
                    g.notified = g.buf.len() >= block;
                    Some(out)
                } else {
                    g.notified = false;
                    None
                }
            };
            if let Some(out) = got {
                tokio::task::yield_now().await;
                return Ok(out);
            }
            let waiter = self.notify.notified();
            match tokio::time::timeout(Duration::from_secs(2), waiter).await {
                Ok(()) => continue,
                Err(_) => {
                    if self.closing.load(Ordering::SeqCst) {
                        return Err("RTL-SDR closed".to_string());
                    }
                    if let Some(failed) = &self.lock().failed {
                        return Err(failed.clone());
                    }
                    return Err("RTL-SDR stream timeout".to_string());
                }
            }
        }
    }
}

unsafe extern "C" fn rtlsdr_read_cb(buf: *mut u8, len: u32, ctx: *mut c_void) {
    if ctx.is_null() || buf.is_null() || len == 0 {
        return;
    }
    let shared = &*(ctx as *const StreamShared);
    let data = std::slice::from_raw_parts(buf, len as usize);
    shared.push(data);
}

// ---------------------------------------------------------------------------
// Device
// ---------------------------------------------------------------------------

fn round1(value: f64) -> f64 {
    (value * 10.0).round_ties_even() / 10.0
}

fn block_bytes(sr: u32) -> usize {
    ((sr as f64 * 0.068).round_ties_even() as usize)
        .saturating_mul(2)
        .max(32_768)
}

#[derive(Default)]
struct ConnState {
    lib: Option<Arc<RtlLib>>,
    handle: Option<SendPtr>,
    worker: Option<JoinHandle<()>>,
    opened: bool,
}

/// RTL-SDR receiver driven directly through librtlsdr's async API.
pub struct RtlsdrDevice {
    index: usize,
    ppm: Mutex<i32>,
    bias_tee: AtomicBool,
    offset_tuning: AtomicBool,
    direct_sampling: Mutex<i32>,
    digital_agc: AtomicBool,
    info: Mutex<SdrInfo>,
    gain_db: Mutex<Option<f64>>,
    dsp: Arc<Mutex<Dsp>>,
    conn: Mutex<ConnState>,
    lifecycle: tokio::sync::Mutex<()>,
    shared: Arc<StreamShared>,
    last_error: Mutex<String>,
    sr_atomic: AtomicU64,
}

impl RtlsdrDevice {
    /// Create a direct RTL-SDR receiver for dongle `index`.
    /// `gain_tenths` is the RF gain in tenths of a dB (`None` = automatic).
    pub fn new(index: usize, sample_rate: u32, gain_tenths: Option<i32>, ppm: i32) -> Self {
        Self::new_with_options(&format!("rtlsdr{index}"), index, sample_rate, gain_tenths, ppm)
    }

    /// Full constructor mirroring `RtlSdrDevice(dev_id, index, sample_rate,
    /// gain_tenths, ppm)` with an explicit device id.
    pub fn new_with_options(
        dev_id: &str,
        index: usize,
        sample_rate: u32,
        gain_tenths: Option<i32>,
        ppm: i32,
    ) -> Self {
        let raw_rate = if sample_rate == 0 { RTL_DEFAULT_RATE } else { sample_rate };
        let rate = raw_rate.clamp(RTL_MIN_RATE, RTL_MAX_RATE);
        let gain_db = gain_tenths.map(|t| t as f64 / 10.0);
        let info = SdrInfo {
            id: dev_id.to_string(),
            name: format!("RTL-SDR (librtlsdr) #{index}"),
            driver: "rtlsdr".into(),
            min_freq: RTL_MIN_FREQ,
            max_freq: RTL_MAX_FREQ,
            sample_rate: rate as u64,
            connected: false,
            tuner: String::new(),
            max_sample_rate: RTL_MAX_RATE as u64,
            gain_db: gain_db.map(round1),
        };
        let mut dsp = Dsp::new(rate);
        dsp.emit_psd_db = true;
        let block = block_bytes(rate);
        Self {
            index,
            ppm: Mutex::new(ppm),
            bias_tee: AtomicBool::new(false),
            offset_tuning: AtomicBool::new(false),
            direct_sampling: Mutex::new(0),
            digital_agc: AtomicBool::new(false),
            info: Mutex::new(info),
            gain_db: Mutex::new(gain_db),
            dsp: Arc::new(Mutex::new(dsp)),
            conn: Mutex::new(ConnState::default()),
            lifecycle: tokio::sync::Mutex::new(()),
            shared: Arc::new(StreamShared::new(block)),
            last_error: Mutex::new(String::new()),
            sr_atomic: AtomicU64::new(rate as u64),
        }
    }

    /// Port of `RtltcpDevice.set_compute_mode`: "full" (audio + spectrum),
    /// "spectrum" (spectrum/PSD only) or "skip" (no DSP at all).
    #[allow(dead_code)]
    pub fn set_compute_mode(&self, mode: &str) {
        let value = {
            let m = mode.trim().to_lowercase();
            if m == "spectrum" || m == "skip" { m } else { "full".to_string() }
        };
        let mut dsp = self.dsp.lock().unwrap_or_else(|e| e.into_inner());
        if dsp.compute_mode == value {
            return;
        }
        dsp.compute_mode = value.clone();
        if value == "full" {
            dsp.reset_tails();
        }
    }

    pub fn library_path(&self) -> String {
        library_path()
    }

    fn apply_rate_sync(&self, hz: u32) -> bool {
        let conn = self.conn.lock().unwrap_or_else(|e| e.into_inner());
        let (Some(lib), Some(handle)) = (conn.lib.as_ref(), conn.handle.as_ref()) else {
            return false;
        };
        let rc = unsafe { (lib.set_sample_rate)(handle.0, hz) };
        rc >= 0
    }

    /// Port of `RtlSdrDevice._apply_gain_sync`.
    fn apply_gain_sync(&self) -> bool {
        let conn = self.conn.lock().unwrap_or_else(|e| e.into_inner());
        let (Some(lib), Some(handle)) = (conn.lib.as_ref(), conn.handle.as_ref()) else {
            return false;
        };
        let db = *self.gain_db.lock().unwrap_or_else(|e| e.into_inner());
        let Some(db) = db else {
            // Same semantics as rtl_tcp's gain mode 0: automatic R820T gain.
            let rc = unsafe { (lib.set_tuner_gain_mode)(handle.0, 0) };
            drop(conn);
            self.info.lock().unwrap_or_else(|e| e.into_inner()).gain_db = None;
            return rc >= 0;
        };
        let target = (db.clamp(0.0, 50.0) * 10.0).round_ties_even() as i32;
        let mut chosen = target;
        let count = unsafe { (lib.get_tuner_gains)(handle.0, ptr::null_mut()) };
        if count > 0 {
            let mut gains = vec![0i32; count as usize];
            let got = unsafe { (lib.get_tuner_gains)(handle.0, gains.as_mut_ptr()) };
            let n = got.max(0).min(count) as usize;
            if n > 0 {
                chosen = gains[..n]
                    .iter()
                    .copied()
                    .min_by_key(|value| (*value - target).abs())
                    .unwrap_or(target);
            }
        }
        let ok_mode = unsafe { (lib.set_tuner_gain_mode)(handle.0, 1) } >= 0;
        let ok_gain = unsafe { (lib.set_tuner_gain)(handle.0, chosen) } >= 0;
        drop(conn);
        self.info.lock().unwrap_or_else(|e| e.into_inner()).gain_db =
            Some(round1(chosen as f64 / 10.0));
        ok_mode && ok_gain
    }

    fn apply_hardware_options_sync(&self) -> bool {
        let conn = self.conn.lock().unwrap_or_else(|e| e.into_inner());
        let (Some(lib), Some(handle)) = (conn.lib.as_ref(), conn.handle.as_ref()) else {
            return false;
        };
        let ppm = *self.ppm.lock().unwrap_or_else(|e| e.into_inner());
        let mut ok = unsafe { (lib.set_freq_correction)(handle.0, ppm as c_int) } >= 0;
        match lib.set_bias_tee {
            Some(f) => {
                if unsafe { f(handle.0, self.bias_tee.load(Ordering::SeqCst) as c_int) } < 0 {
                    ok = false;
                }
            }
            None => ok = false,
        }
        match lib.set_offset_tuning {
            Some(f) => {
                if unsafe { f(handle.0, self.offset_tuning.load(Ordering::SeqCst) as c_int) } < 0 {
                    ok = false;
                }
            }
            None => ok = false,
        }
        let mode = *self.direct_sampling.lock().unwrap_or_else(|e| e.into_inner());
        match lib.set_direct_sampling {
            Some(f) => {
                if unsafe { f(handle.0, mode as c_int) } < 0 {
                    ok = false;
                }
            }
            None => ok = false,
        }
        match lib.set_agc_mode {
            Some(f) => {
                if unsafe { f(handle.0, self.digital_agc.load(Ordering::SeqCst) as c_int) } < 0 {
                    ok = false;
                }
            }
            None => ok = false,
        }
        ok
    }

    fn set_last_error(&self, message: String) {
        *self.last_error.lock().unwrap_or_else(|e| e.into_inner()) = message;
    }

    fn open_setup(&self) -> Result<(), String> {
        let lib = load_library().ok_or_else(|| "librtlsdr library not found".to_string())?;
        let count = unsafe { (lib.get_device_count)() } as usize;
        if count == 0 {
            return Err("No RTL-SDR device found".to_string());
        }
        if self.index >= count {
            return Err(format!(
                "No RTL-SDR device found at index {} ({} connected)",
                self.index, count
            ));
        }
        let mut raw_handle: *mut c_void = ptr::null_mut();
        let rc = unsafe { (lib.open)(&mut raw_handle as *mut *mut c_void, self.index as u32) };
        if rc != 0 || raw_handle.is_null() {
            return Err(format!("rtlsdr_open({}) failed ({})", self.index, rc));
        }
        let handle = SendPtr(raw_handle);
        {
            let mut conn = self.conn.lock().unwrap_or_else(|e| e.into_inner());
            conn.lib = Some(lib.clone());
            conn.handle = Some(handle);
            conn.opened = true;
        }
        let rate = self.sr_atomic.load(Ordering::Relaxed) as u32;
        self.shared.prepare_open(block_bytes(rate));

        let result: Result<(), String> = (|| {
            let tuner_id = lib.get_tuner_type.map(|f| unsafe { f(handle.0) }).unwrap_or(0);
            let tuner = tuner_name(tuner_id);
            let raw_name = device_name(&lib, self.index);
            {
                let mut info = self.info.lock().unwrap_or_else(|e| e.into_inner());
                info.tuner = tuner;
                if !raw_name.is_empty() {
                    info.name = format!("RTL-SDR {}", raw_name);
                }
                info.sample_rate = rate as u64;
                info.max_sample_rate = RTL_MAX_RATE as u64;
            }
            let _ = self.apply_rate_sync(rate);
            let _ = self.apply_gain_sync();
            let _ = self.apply_hardware_options_sync();
            let freq = self.dsp.lock().unwrap_or_else(|e| e.into_inner()).freq;
            if freq != 0 {
                let _ = unsafe { (lib.set_center_freq)(handle.0, freq as u32) };
            }
            self.shared.clear_ring();
            let _ = unsafe { (lib.reset_buffer)(handle.0) };

            let ctx_addr = Arc::as_ptr(&self.shared) as usize;
            let shared = self.shared.clone();
            let read_async = lib.read_async;
            let index = self.index;
            let handle_addr = handle.0 as usize;
            let worker = std::thread::Builder::new()
                .name(format!("rtlsdr-rx-{index}"))
                .spawn(move || {
                    let ctx = ctx_addr as *mut c_void;
                    let dev = handle_addr as *mut c_void;
                    let outcome = std::panic::catch_unwind(std::panic::AssertUnwindSafe(|| unsafe {
                        read_async(dev, rtlsdr_read_cb, ctx, 0, 0)
                    }));
                    match outcome {
                        Ok(rc) => {
                            if !shared.is_closing() && rc != 0 {
                                shared.set_failed(format!("librtlsdr stream stopped ({rc})"));
                            }
                        }
                        Err(_) => {
                            if !shared.is_closing() {
                                shared.set_failed("librtlsdr async worker failed".to_string());
                            }
                        }
                    }
                })
                .map_err(|e| format!("cannot start librtlsdr reader thread: {e}"))?;
            {
                let mut conn = self.conn.lock().unwrap_or_else(|e| e.into_inner());
                conn.worker = Some(worker);
            }
            self.info.lock().unwrap_or_else(|e| e.into_inner()).connected = true;
            Ok(())
        })();
        result
    }

    async fn close_inner(&self) {
        self.shared.begin_close();
        let (lib, handle, worker) = {
            let mut conn = self.conn.lock().unwrap_or_else(|e| e.into_inner());
            conn.opened = false;
            (conn.lib.take(), conn.handle.take(), conn.worker.take())
        };
        if let (Some(lib), Some(handle)) = (&lib, &handle) {
            let _ = unsafe { (lib.cancel_async)(handle.0) };
        }
        self.shared.begin_close();
        if let Some(worker) = worker {
            if worker.thread().id() != std::thread::current().id() {
                let join_task = tokio::task::spawn_blocking(move || {
                    let _ = worker.join();
                });
                let _ = tokio::time::timeout(Duration::from_millis(1500), join_task).await;
            }
        }
        if let (Some(lib), Some(handle)) = (&lib, &handle) {
            let lib = lib.clone();
            let h_addr = handle.0 as usize;
            let _ = tokio::task::spawn_blocking(move || unsafe {
                let _ = (lib.close)(h_addr as *mut c_void);
            })
            .await;
        }
        self.shared.clear_ring();
        self.info.lock().unwrap_or_else(|e| e.into_inner()).connected = false;
    }
}

impl Drop for RtlsdrDevice {
    fn drop(&mut self) {
        // Best-effort teardown when close() was never awaited.
        let (lib, handle, worker) = {
            let mut conn = self.conn.lock().unwrap_or_else(|e| e.into_inner());
            conn.opened = false;
            (conn.lib.take(), conn.handle.take(), conn.worker.take())
        };
        self.shared.begin_close();
        if let (Some(lib), Some(handle)) = (&lib, &handle) {
            let _ = unsafe { (lib.cancel_async)(handle.0) };
            self.shared.begin_close();
        }
        if let Some(worker) = worker {
            if worker.thread().id() != std::thread::current().id() {
                let _ = worker.join();
            }
        }
        if let (Some(lib), Some(handle)) = (&lib, &handle) {
            let _ = unsafe { (lib.close)(handle.0) };
        }
    }
}

#[async_trait]
impl SdrDevice for RtlsdrDevice {
    fn info(&self) -> SdrInfo {
        self.info.lock().unwrap_or_else(|e| e.into_inner()).clone()
    }

    fn sample_rate(&self) -> u32 {
        self.sr_atomic.load(Ordering::Relaxed) as u32
    }

    fn last_error(&self) -> String {
        self.last_error.lock().unwrap_or_else(|e| e.into_inner()).clone()
    }

    fn set_compute_mode(&self, mode: &str) {
        RtlsdrDevice::set_compute_mode(self, mode);
    }

    async fn open(&self) -> Result<(), String> {
        let _life = self.lifecycle.lock().await;
        {
            let conn = self.conn.lock().unwrap_or_else(|e| e.into_inner());
            if conn.opened && conn.handle.is_some() {
                return Ok(());
            }
        }
        match self.open_setup() {
            Ok(()) => {
                self.last_error.lock().unwrap_or_else(|e| e.into_inner()).clear();
                Ok(())
            }
            Err(e) => {
                self.close_inner().await;
                self.set_last_error(e.clone());
                Err(e)
            }
        }
    }

    async fn close(&self) -> Result<(), String> {
        let _life = self.lifecycle.lock().await;
        self.close_inner().await;
        Ok(())
    }

    async fn tune(&self, freq: u64, mode: &str) -> Result<(), String> {
        let changed = {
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
            if changed {
                dsp.reset_filters();
            }
            changed
        };
        if changed {
            let res = {
                let conn = self.conn.lock().unwrap_or_else(|e| e.into_inner());
                match (conn.lib.as_ref(), conn.handle.as_ref()) {
                    (Some(lib), Some(handle)) if conn.opened => {
                        let rc = unsafe { (lib.set_center_freq)(handle.0, freq as u32) };
                        if rc < 0 {
                            Err(format!("rtlsdr_set_center_freq({freq}) failed ({rc})"))
                        } else {
                            Ok(())
                        }
                    }
                    _ => Ok(()),
                }
            };
            if let Err(e) = res {
                self.set_last_error(e.clone());
                return Err(e);
            }
        }
        Ok(())
    }

    async fn read(&self) -> Result<AudioChunk, String> {
        let raw = match self.shared.take_block().await {
            Ok(raw) => raw,
            Err(e) => {
                self.set_last_error(e.clone());
                return Err(e);
            }
        };
        let dsp = self.dsp.clone();
        let processed = tokio::task::spawn_blocking(move || {
            let mut guard = dsp.lock().unwrap_or_else(|e| e.into_inner());
            let mut chunk = guard.demod(&raw);
            chunk.spectrum_bins = chunk.spectrum.as_ref().map(|s| s.len()).unwrap_or(0);
            (chunk, raw)
        })
        .await;
        let (mut chunk, raw) = match processed {
            Ok(result) => result,
            Err(e) => {
                let msg = format!("RTL-SDR DSP worker failed: {e}");
                self.set_last_error(msg.clone());
                return Err(msg);
            }
        };
        chunk.iq_cu8 = Some(raw);
        Ok(chunk)
    }

    async fn skip(&self) -> Result<(), String> {
        self.shared.take_block().await.map(|_| ())
    }

    async fn drain(&self) -> Result<usize, String> {
        let mut g = self.shared.lock();
        let discarded = g.buf.len();
        g.buf.clear();
        g.notified = false;
        Ok(discarded)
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
        let mut changed = false;
        if let Some(a) = avg {
            let v = a.clamp(1, 12);
            if v != dsp.wf_avg {
                dsp.wf_avg = v;
                changed = true;
            }
        }
        if let Some(f) = flatten {
            if f != dsp.wf_flatten {
                dsp.wf_flatten = f;
                changed = true;
            }
        }
        if changed {
            dsp.reset_filters();
        }
    }

    fn set_spectrum_fps(&self, fps: &str) {
        let text = fps.trim().to_lowercase();
        let mut dsp = self.dsp.lock().unwrap_or_else(|e| e.into_inner());
        if text.is_empty() || matches!(text.as_str(), "auto" | "0" | "none" | "off") {
            dsp.spectrum_min_interval = 0.0;
            return;
        }
        let Ok(value) = text.replace(',', ".").parse::<f64>() else {
            return;
        };
        if !value.is_finite() || value <= 0.0 {
            return;
        }
        let value = value.clamp(1.0, 60.0);
        // Aim slightly below the requested period so the gate lands on the
        // intended chunk boundary (15->64 ms, 20->48 ms, 30->32 ms).
        dsp.spectrum_min_interval = (1.0 / value - 0.006).max(0.010);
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
        let limit = dsp.sample_rate as f64 * 0.47;
        let value = (hz as f64).clamp(-limit, limit);
        dsp.offset_hz = value as i64;
        dsp.mix_phase = 0.0;
        dsp.iq_tail.clear();
        dsp.audio_tail.clear();
        dsp.base_tail.clear();
        dsp.decim_tail.clear();
        dsp.fused_tail.clear();
        dsp.fused_pos = 0;
        true
    }

    async fn set_gain(&self, db: Option<f64>) -> bool {
        let parsed = match db {
            None => None,
            Some(v) => {
                if !v.is_finite() {
                    return false;
                }
                Some(v.clamp(0.0, 50.0))
            }
        };
        *self.gain_db.lock().unwrap_or_else(|e| e.into_inner()) = parsed;
        self.info.lock().unwrap_or_else(|e| e.into_inner()).gain_db = parsed.map(round1);
        let opened = self.conn.lock().unwrap_or_else(|e| e.into_inner()).opened;
        if opened {
            let _ = self.apply_gain_sync();
        }
        self.dsp.lock().unwrap_or_else(|e| e.into_inner()).reset_filters();
        true
    }

    fn hardware_options(&self) -> Option<Value> {
        let ppm = *self.ppm.lock().unwrap_or_else(|e| e.into_inner());
        let direct = *self.direct_sampling.lock().unwrap_or_else(|e| e.into_inner());
        Some(json!({
            "ppm": ppm,
            "ppm_supported": true,
            "bias_tee": self.bias_tee.load(Ordering::SeqCst),
            "bias_tee_supported": true,
            "offset_tuning": self.offset_tuning.load(Ordering::SeqCst),
            "offset_tuning_supported": true,
            "direct_sampling": direct,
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
                *self.ppm.lock().unwrap_or_else(|e| e.into_inner()) = parsed as i32;
            }
            "bias_tee" => {
                let Some(parsed) = parse_option_bool(value) else {
                    return false;
                };
                self.bias_tee.store(parsed, Ordering::SeqCst);
            }
            "offset_tuning" => {
                let Some(parsed) = parse_option_bool(value) else {
                    return false;
                };
                self.offset_tuning.store(parsed, Ordering::SeqCst);
            }
            "digital_agc" => {
                let Some(parsed) = parse_option_bool(value) else {
                    return false;
                };
                self.digital_agc.store(parsed, Ordering::SeqCst);
            }
            "direct_sampling" => {
                let Some(parsed) = parse_option_i64(value, 0, 2) else {
                    return false;
                };
                *self.direct_sampling.lock().unwrap_or_else(|e| e.into_inner()) = parsed as i32;
            }
            _ => return false,
        }
        let opened = self.conn.lock().unwrap_or_else(|e| e.into_inner()).opened;
        if opened && !self.apply_hardware_options_sync() {
            return false;
        }
        self.dsp
            .lock()
            .unwrap_or_else(|e| e.into_inner())
            .reset_filters();
        true
    }

    async fn set_sample_rate(&self, hz: u32) -> bool {
        if !(RTL_MIN_RATE..=RTL_MAX_RATE).contains(&hz) {
            return false;
        }
        let opened = self.conn.lock().unwrap_or_else(|e| e.into_inner()).opened;
        if opened && !self.apply_rate_sync(hz) {
            self.set_last_error(format!("rtlsdr_set_sample_rate({hz}) failed"));
            return false;
        }
        self.sr_atomic.store(hz as u64, Ordering::Relaxed);
        {
            let mut dsp = self.dsp.lock().unwrap_or_else(|e| e.into_inner());
            dsp.sample_rate = hz;
            dsp.reset_tails();
            dsp.reset_filters();
            dsp.filter_cache.clear();
            dsp.deemph = 0.0;
        }
        self.shared.set_block(block_bytes(hz));
        self.shared.clear_ring();
        self.info.lock().unwrap_or_else(|e| e.into_inner()).sample_rate = hz as u64;
        tokio::time::sleep(Duration::from_millis(30)).await;
        true
    }

    /// `iq_cu8` is always attached to every chunk (like Python's direct
    /// RtlSdrDevice), so there is nothing to toggle; kept for API parity.
    fn set_iq_recording_enabled(&self, _enabled: bool) {}

    /// Python's direct RtlSdrDevice has `restart_source = None`; recovery is
    /// driven by the engine closing/reopening the device after a read error.
    fn notify_failure(&self) {}
}

// ---------------------------------------------------------------------------
// Tests (pure helpers / offline DSP; no hardware required)
// ---------------------------------------------------------------------------

#[cfg(test)]
mod tests {
    use super::*;
    use num_complex::Complex32;
    use std::f64::consts::PI;

    #[test]
    fn block_bytes_matches_python() {
        assert_eq!(block_bytes(240_000), 32_768);
        assert_eq!(block_bytes(2_400_000), 326_400);
        assert_eq!(block_bytes(3_200_000), 435_200);
    }

    #[test]
    fn tuner_name_matches_python() {
        assert_eq!(tuner_name(0), "Unknown");
        assert_eq!(tuner_name(1), "E4000");
        assert_eq!(tuner_name(5), "R820T");
        assert_eq!(tuner_name(6), "R828D");
        assert_eq!(tuner_name(9), "Tuner 9");
    }

    #[test]
    fn constructor_clamps_and_formats_info() {
        let dev = RtlsdrDevice::new(1, 0, Some(125), 3);
        let info = dev.info();
        assert_eq!(info.id, "rtlsdr1");
        assert_eq!(info.name, "RTL-SDR (librtlsdr) #1");
        assert_eq!(info.driver, "rtlsdr");
        assert_eq!(info.min_freq, RTL_MIN_FREQ);
        assert_eq!(info.max_freq, RTL_MAX_FREQ);
        assert_eq!(info.sample_rate, 2_400_000);
        assert_eq!(info.max_sample_rate, RTL_MAX_RATE as u64);
        assert_eq!(info.gain_db, Some(12.5));
        assert!(!info.connected);
        assert_eq!(dev.sample_rate(), 2_400_000);

        assert_eq!(RtlsdrDevice::new(0, 50_000, None, 0).sample_rate(), RTL_MIN_RATE);
        assert_eq!(RtlsdrDevice::new(0, 9_000_000, None, 0).sample_rate(), RTL_MAX_RATE);
        assert_eq!(RtlsdrDevice::new(0, 1_024_000, None, 0).info().gain_db, None);
    }

    fn tone_cu8(sample_rate: u32, samples: usize) -> Vec<u8> {
        let mut raw = Vec::with_capacity(samples * 2);
        for i in 0..samples {
            let phase = 2.0 * PI * 1000.0 * i as f64 / sample_rate as f64;
            let re = (phase.cos() * 0.5 * 127.5 + 127.5).clamp(0.0, 255.0) as u8;
            let im = (phase.sin() * 0.5 * 127.5 + 127.5).clamp(0.0, 255.0) as u8;
            raw.push(re);
            raw.push(im);
        }
        raw
    }

    #[test]
    fn dsp_reuse_matches_direct_backend_chunk_fields() {
        let raw = tone_cu8(240_000, 24_000);
        let mut dsp = Dsp::new(240_000);
        // rtl_tcp default shape stays unchanged (no psd_db).
        let rtltcp_chunk = dsp.demod(&raw);
        assert!(rtltcp_chunk.psd_db.is_none());
        assert_eq!(rtltcp_chunk.psd_span_hz, 0.0);
        assert!(rtltcp_chunk.spectrum.is_some());

        let mut dsp = Dsp::new(240_000);
        dsp.emit_psd_db = true;
        let chunk = dsp.demod(&raw);
        assert!(chunk.iq_cu8.is_none(), "read() attaches iq_cu8");
        assert_eq!(chunk.spectrum.as_ref().map(|s| s.len()), Some(1024));
        assert_eq!(chunk.psd_db.as_ref().map(|p| p.len()), Some(1024));
        assert_eq!(chunk.spectrum_span_hz, 240_000.0);
        assert_eq!(chunk.psd_span_hz, 240_000.0);
        assert!(chunk.noise_db.is_some());
        assert!(!chunk.pcm.is_empty());

        dsp.compute_mode = "spectrum".into();
        let chunk = dsp.demod(&raw);
        assert!(chunk.pcm.is_empty());
        assert!(chunk.spectrum.is_some());
        assert!(chunk.psd_db.is_some());
        assert_eq!(chunk.psd_span_hz, 240_000.0);
        let raw_iq: &Vec<Complex32> = chunk.raw_iq.as_ref().expect("raw_iq in spectrum mode");
        assert_eq!(raw_iq.len(), raw.len() / 2);
        assert_eq!(chunk.raw_iq_scale, 1.0);

        dsp.compute_mode = "skip".into();
        let chunk = dsp.demod(&raw);
        assert!(chunk.pcm.is_empty());
        assert!(chunk.spectrum.is_none());
        assert!(chunk.psd_db.is_none());
        assert_eq!(chunk.rssi, -100.0);
        assert_eq!(chunk.psd_span_hz, 0.0);
    }

    #[cfg(test)]
    #[tokio::test]
    async fn ring_buffer_assembles_blocks_and_closing_wakes_reader() {
        let dev = RtlsdrDevice::new(0, 240_000, None, 0);
        let block = block_bytes(240_000);
        dev.shared.prepare_open(block);
        let half = vec![1u8; block / 2];
        dev.shared.push(&half);
        let shared = dev.shared.clone();
        let shared2 = shared.clone();
        let pusher = tokio::spawn(async move {
            tokio::time::sleep(Duration::from_millis(40)).await;
            shared2.push(&half);
        });
        let got = shared.take_block().await.expect("one block");
        assert_eq!(got.len(), block);
        assert!(got.iter().all(|&b| b == 1));
        pusher.await.unwrap();

        // drain drops buffered stale data
        shared.push(&vec![2u8; block]);
        assert_eq!(dev.drain().await.unwrap(), block);
        assert_eq!(dev.drain().await.unwrap(), 0);

        // closing wakes a blocked take_block with a clean error
        let shared3 = shared.clone();
        let closer = tokio::spawn(async move {
            tokio::time::sleep(Duration::from_millis(40)).await;
            shared3.begin_close();
        });
        let err = shared.take_block().await.expect_err("closed");
        assert_eq!(err, "RTL-SDR closed");
        closer.await.unwrap();
    }

    #[test]
    fn device_count_runs_without_crashing() {
        let count = device_count();
        assert_eq!(list_devices().len(), count);
        assert_eq!(list_device_strings().len(), count);
        let _ = library_path();
    }
}
