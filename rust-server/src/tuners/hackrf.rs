// SPDX-License-Identifier: GPL-3.0-or-later
//! HackRF One SDR backend through libhackrf (port of tuners/hackrf.py).
//!
//! libhackrf streams interleaved signed 8-bit I/Q samples from its
//! asynchronous USB RX callback into a bounded ring buffer (oldest data is
//! dropped when the DSP falls behind).  The DSP pipeline mirrors the Python
//! backend: per-block complex-mean removal (zero-IF LO leakage), a Welch
//! panorama with per-segment DC removal and centre-bin interpolation,
//! software VFO + decimation, channel/audio FIR filtering, WFM/NFM/AM/SSB
//! demodulation and the digital-modes discriminator output.
use super::base::{
    default_bandwidth, is_digital, now_ts, parse_option_bool, parse_option_i64,
    AudioChunk, GainProfile, SdrDevice, SPECTRUM_BINS, SPECTRUM_HI_DB, SPECTRUM_LO_DB,
};
use super::fastdecim::{split_fast_decim, FastStage};
use crate::analysis::percentile;
use crate::models::SdrInfo;
use async_trait::async_trait;
use libloading::Library;
use num_complex::Complex32;
use rustfft::FftPlanner;
use serde::Serialize;
use std::collections::{HashMap, HashSet, VecDeque};
use std::ffi::{c_char, c_int, c_void, CStr};
use std::f64::consts::PI;
use std::path::{Path, PathBuf};
use std::ptr;
use std::sync::atomic::{AtomicBool, AtomicU64, AtomicUsize, Ordering};
use std::sync::{Arc, Mutex, MutexGuard};
use serde_json::{json, Value};
use std::time::{Duration, Instant};
use tokio::sync::Notify;

// ---------------------------------------------------------------------------
// Constants (mirroring tuners/hackrf.py)
// ---------------------------------------------------------------------------

/// USB vendor id of Great Scott Gadgets boards.
pub const HACKRF_VID: u16 = 0x1D50;
/// HackRF One product id.
pub const HACKRF_PID_ONE: u16 = 0x6089;
/// Jawbreaker product id.
pub const HACKRF_PID_JAWBREAKER: u16 = 0x604B;
/// rad1o product id.
pub const HACKRF_PID_RAD1O: u16 = 0xCC15;

pub const MIN_SAMPLE_RATE: u32 = 2_000_000;
pub const MAX_SAMPLE_RATE: u32 = 20_000_000;
const BASEBAND_FILTER_CHOICES: [u32; 16] = [
    1_750_000, 2_500_000, 3_500_000, 5_000_000,
    5_500_000, 6_000_000, 7_000_000, 8_000_000,
    9_000_000, 10_000_000, 12_000_000, 14_000_000,
    15_000_000, 20_000_000, 24_000_000, 28_000_000,
];
pub const DEFAULT_SAMPLE_RATE: u32 = 8_000_000;
pub const MIN_FREQ: u64 = 1_000_000;
pub const MAX_FREQ: u64 = 6_000_000_000;

const ADC_SCALE: f32 = 128.0;
const CHUNK_SECONDS: f64 = 0.016; // ~16 ms DSP blocks
const SPECTRUM_EVERY: usize = 1; // candidates each chunk; wall-time gate below
const SPECTRUM_MIN_INTERVAL: f64 = 0.056; // ~64 ms waterfall rows (~15.6 fps)
const RX_QUEUE_LIMIT: usize = 8 * 1024 * 1024; // protect against runaway backlog
const BOARD_ID_UNDETECTED: u8 = 0xFF;
const DEFAULT_FREQ: u64 = 100_000_000;
const DEFAULT_DEV_ID: &str = "hackrf0";
const DRIVER_ID: &str = "hackrf";
const DEFAULT_BOARD_NAME: &str = "HackRF One";

// DSP constants (same as the RTL-TCP backend / Python rtltcp.py).
const OUT_SR: f64 = 16_000.0;
const DEMOD_SR: f64 = 240_000.0;
const WFM_DEVIATION: f64 = 75_000.0;
const DEEMPH_TAU: f64 = 50e-6;
const DECIM_TAPS_PER_PHASE: usize = 56;
const SPECTRUM_SEGMENTS: usize = 8;
const FAST_DECIM_MIN_SR: f64 = 4_000_000.0;
const FAST_DECIM_STOP_DB: f64 = 70.0;
const FAST_DECIM_FC: f64 = 105_000.0;

// ---------------------------------------------------------------------------
// libhackrf C ABI
// ---------------------------------------------------------------------------

#[repr(C)]
struct HackrfDeviceRaw {
    _private: [u8; 0],
}

#[repr(C)]
struct HackrfDeviceList {
    serial_numbers: *mut *mut c_char,
    usb_board_ids: *mut c_int,
    usb_device_index: *mut c_int,
    devicecount: c_int,
    usb_devices: *mut *mut c_void,
    usb_devicecount: c_int,
}

#[repr(C)]
struct HackrfTransfer {
    device: *mut c_void,
    buffer: *mut u8,
    buffer_length: c_int,
    valid_length: c_int,
    rx_ctx: *mut c_void,
    tx_ctx: *mut c_void,
}

type HackrfSampleBlockCb = extern "C" fn(*mut HackrfTransfer) -> c_int;
type HackrfDevicePtr = *mut HackrfDeviceRaw;

type FnInit = unsafe extern "C" fn() -> c_int;
type FnDeviceList = unsafe extern "C" fn() -> *mut HackrfDeviceList;
type FnDeviceListOpen = unsafe extern "C" fn(*mut HackrfDeviceList, c_int, *mut HackrfDevicePtr) -> c_int;
type FnDeviceListFree = unsafe extern "C" fn(*mut HackrfDeviceList);
type FnOpenBySerial = unsafe extern "C" fn(*const c_char, *mut HackrfDevicePtr) -> c_int;
type FnOpen = unsafe extern "C" fn(*mut HackrfDevicePtr) -> c_int;
type FnClose = unsafe extern "C" fn(HackrfDevicePtr) -> c_int;
type FnStartRx = unsafe extern "C" fn(HackrfDevicePtr, HackrfSampleBlockCb, *mut c_void) -> c_int;
type FnStopRx = unsafe extern "C" fn(HackrfDevicePtr) -> c_int;
type FnIsStreaming = unsafe extern "C" fn(HackrfDevicePtr) -> c_int;
type FnSetFreq = unsafe extern "C" fn(HackrfDevicePtr, u64) -> c_int;
type FnSetFreqExplicit = unsafe extern "C" fn(HackrfDevicePtr, u64, u64, c_int) -> c_int;
type FnSetSampleRate = unsafe extern "C" fn(HackrfDevicePtr, f64) -> c_int;
type FnSetU32 = unsafe extern "C" fn(HackrfDevicePtr, u32) -> c_int;
type FnSetU8 = unsafe extern "C" fn(HackrfDevicePtr, u8) -> c_int;
type FnBoardIdRead = unsafe extern "C" fn(HackrfDevicePtr, *mut u8) -> c_int;
type FnVersionRead = unsafe extern "C" fn(HackrfDevicePtr, *mut c_char, u8) -> c_int;
type FnName = unsafe extern "C" fn(c_int) -> *const c_char;
type FnGetTransferBufferSize = unsafe extern "C" fn(HackrfDevicePtr) -> usize;

/// Loaded `libhackrf.dll` plus the function table used by the backend.
#[allow(dead_code)]
struct Libhackrf {
    path: String,
    // Dropped last: keeps the module (and its dependencies) loaded while the
    // function pointers below are still reachable.
    _library: Library,
    _deps: Vec<Library>,
    hackrf_init: FnInit,
    hackrf_device_list: FnDeviceList,
    hackrf_device_list_open: FnDeviceListOpen,
    hackrf_device_list_free: FnDeviceListFree,
    hackrf_open_by_serial: FnOpenBySerial,
    hackrf_open: FnOpen,
    hackrf_close: FnClose,
    hackrf_start_rx: FnStartRx,
    hackrf_stop_rx: Option<FnStopRx>,
    hackrf_is_streaming: Option<FnIsStreaming>,
    hackrf_set_freq: FnSetFreq,
    hackrf_set_freq_explicit: Option<FnSetFreqExplicit>,
    hackrf_set_sample_rate: FnSetSampleRate,
    hackrf_set_baseband_filter_bandwidth: FnSetU32,
    hackrf_set_amp_enable: FnSetU8,
    hackrf_set_lna_gain: FnSetU32,
    hackrf_set_vga_gain: FnSetU32,
    hackrf_set_antenna_enable: FnSetU8,
    hackrf_board_id_read: FnBoardIdRead,
    hackrf_version_string_read: FnVersionRead,
    hackrf_error_name: FnName,
    hackrf_board_id_name: FnName,
    hackrf_get_transfer_buffer_size: Option<FnGetTransferBufferSize>,
}

static LIB_CACHE: Mutex<Option<Arc<Libhackrf>>> = Mutex::new(None);

fn push_candidate(out: &mut Vec<PathBuf>, seen: &mut HashSet<String>, path: PathBuf) {
    if path.as_os_str().is_empty() {
        return;
    }
    let key = path.to_string_lossy().to_lowercase();
    if seen.insert(key) {
        out.push(path);
    }
}

fn push_root_tree(out: &mut Vec<PathBuf>, seen: &mut HashSet<String>, start: &Path, levels: usize) {
    let mut cur = Some(start);
    for _ in 0..=levels {
        let Some(dir) = cur else { break };
        push_candidate(out, seen, dir.to_path_buf());
        cur = dir.parent();
    }
}

/// Candidate library locations in priority order: explicit env override, exe
/// directory (and its ancestors), working directory, SDRSCAN_HOME, the
/// configured rtl_tcp directory, the crate/repo roots and the bundled vendor
/// directories (`vendor/windows-hackrf`, `vendor/windows-rtlsdr`, ...).
fn libhackrf_candidates() -> Vec<PathBuf> {
    let mut out: Vec<PathBuf> = Vec::new();
    let mut seen: HashSet<String> = HashSet::new();

    if let Ok(raw) = std::env::var("SDRSCAN_HACKRF_LIB") {
        let text = raw.trim();
        if !text.is_empty() {
            push_candidate(&mut out, &mut seen, PathBuf::from(text));
        }
    }

    let mut roots: Vec<PathBuf> = Vec::new();
    let mut seen_roots: HashSet<String> = HashSet::new();

    if let Ok(exe) = std::env::current_exe() {
        if let Some(dir) = exe.parent() {
            push_root_tree(&mut roots, &mut seen_roots, dir, 5);
        }
    }
    if let Ok(cwd) = std::env::current_dir() {
        push_root_tree(&mut roots, &mut seen_roots, &cwd, 4);
    }
    if let Ok(home) = std::env::var("SDRSCAN_HOME") {
        let text = home.trim();
        if !text.is_empty() {
            push_root_tree(&mut roots, &mut seen_roots, Path::new(text), 3);
        }
    }
    if let Ok(exe) = std::env::var("SDRSCAN_RTL_TCP_EXE") {
        let text = exe.trim();
        if !text.is_empty() {
            if let Some(dir) = Path::new(text).parent() {
                if !dir.as_os_str().is_empty() {
                    push_candidate(&mut roots, &mut seen_roots, dir.to_path_buf());
                }
            }
        }
    }
    if crate::config::is_initialized() {
        let cfg = crate::config::global();
        let text = cfg.rtl_tcp_exe.trim();
        if !text.is_empty() {
            if let Some(dir) = Path::new(text).parent() {
                if !dir.as_os_str().is_empty() {
                    push_candidate(&mut roots, &mut seen_roots, dir.to_path_buf());
                }
            }
        }
    }
    // Compile-time crate directory: <repo>/rust-server -> <repo>/vendor/...
    let manifest = PathBuf::from(env!("CARGO_MANIFEST_DIR"));
    push_root_tree(&mut roots, &mut seen_roots, &manifest, 4);

    #[cfg(windows)]
    let names: &[&str] = &["libhackrf.dll", "hackrf.dll"];
    #[cfg(not(windows))]
    let names: &[&str] = &["libhackrfusb.so", "libhackrf.so.0", "libhackrf.so"];

    let subs: &[&str] = &[
        "",
        "vendor/windows-hackrf",
        "windows-hackrf",
        "vendor/windows-rtlsdr",
        "vendor",
        "windows-rtlsdr",
    ];
    for root in &roots {
        for sub in subs {
            let base = if sub.is_empty() {
                root.clone()
            } else {
                root.join(sub)
            };
            for name in names {
                push_candidate(&mut out, &mut seen, base.join(name));
            }
        }
    }
    for name in names {
        push_candidate(&mut out, &mut seen, PathBuf::from(name));
    }
    #[cfg(not(windows))]
    {
        for p in [
            "/usr/lib/x86_64-linux-gnu/libhackrf.so.0",
            "/usr/lib/aarch64-linux-gnu/libhackrf.so.0",
            "/usr/lib/libhackrf.so.0",
            "/usr/local/lib/libhackrf.so.0",
        ] {
            push_candidate(&mut out, &mut seen, PathBuf::from(p));
        }
    }
    out
}

fn open_dll(path: &Path) -> Result<Library, String> {
    #[cfg(windows)]
    {
        use libloading::os::windows::{Library as WinLibrary, LOAD_WITH_ALTERED_SEARCH_PATH};
        // LOAD_WITH_ALTERED_SEARCH_PATH makes the DLL's own directory the
        // first place Windows looks for its dependent DLLs (only valid for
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

/// Directories that may hold `libusb-1.0.dll` for a dynamically linked
/// libhackrf build (the bundled DLL links libusb statically).
#[cfg(windows)]
fn libusb_dirs_for(path: &Path) -> Vec<PathBuf> {
    let mut dirs: Vec<PathBuf> = Vec::new();
    let mut seen: HashSet<String> = HashSet::new();
    let mut add = |p: PathBuf| {
        if p.as_os_str().is_empty() {
            return;
        }
        let key = p.to_string_lossy().to_lowercase();
        if seen.insert(key) {
            dirs.push(p);
        }
    };
    if let Some(dir) = path.parent() {
        if !dir.as_os_str().is_empty() {
            add(dir.to_path_buf());
            add(dir.join("..").join("windows-rtlsdr"));
            add(dir.join("..").join("vendor").join("windows-rtlsdr"));
        } else {
            add(PathBuf::from("vendor").join("windows-rtlsdr"));
            add(PathBuf::from("windows-rtlsdr"));
        }
    }
    if let Ok(exe) = std::env::current_exe() {
        if let Some(dir) = exe.parent() {
            add(dir.to_path_buf());
            add(dir.join("vendor").join("windows-rtlsdr"));
            add(dir.join("windows-rtlsdr"));
        }
    }
    if let Ok(cwd) = std::env::current_dir() {
        add(cwd.join("vendor").join("windows-rtlsdr"));
        add(cwd.join("windows-rtlsdr"));
    }
    if let Ok(home) = std::env::var("SDRSCAN_HOME") {
        let text = home.trim();
        if !text.is_empty() {
            add(Path::new(text).join("vendor").join("windows-rtlsdr"));
            add(Path::new(text).join("windows-rtlsdr"));
        }
    }
    let manifest = PathBuf::from(env!("CARGO_MANIFEST_DIR"));
    add(manifest.join("..").join("vendor").join("windows-rtlsdr"));
    add(manifest.join("vendor").join("windows-rtlsdr"));
    dirs
}

/// Load one DLL candidate.  On Windows, when loading fails (typically a
/// missing dependent DLL), preload `libusb-1.0.dll` from the sibling vendor
/// directory and retry once.
fn load_library_with_deps(path: &Path) -> Result<(Library, Vec<Library>), String> {
    let first_err = match open_dll(path) {
        Ok(lib) => return Ok((lib, Vec::new())),
        Err(e) => e,
    };
    #[cfg(windows)]
    {
        let mut deps: Vec<Library> = Vec::new();
        let mut tried: HashSet<String> = HashSet::new();
        for dir in libusb_dirs_for(path) {
            let cand = dir.join("libusb-1.0.dll");
            if !cand.is_file() {
                continue;
            }
            let key = cand.to_string_lossy().to_lowercase();
            if !tried.insert(key) {
                continue;
            }
            if let Ok(dep) = open_dll(&cand) {
                deps.push(dep);
                if let Ok(lib) = open_dll(path) {
                    return Ok((lib, deps));
                }
                break;
            }
        }
    }
    Err(first_err)
}

fn get_required<T: Copy>(lib: &Library, symbol: &[u8]) -> Result<T, String> {
    let name = String::from_utf8_lossy(symbol);
    let name = name.trim_end_matches('\0');
    match unsafe { lib.get::<T>(symbol) } {
        Ok(sym) => Ok(*sym),
        Err(e) => Err(format!("{name}: {e}")),
    }
}

fn get_optional<T: Copy>(lib: &Library, symbol: &[u8]) -> Option<T> {
    unsafe { lib.get::<T>(symbol).ok().map(|sym| *sym) }
}

fn error_text_with(error_name: FnName, rc: c_int) -> String {
    unsafe {
        let raw = error_name(rc);
        if !raw.is_null() {
            let name = CStr::from_ptr(raw).to_string_lossy();
            return format!("{} ({rc})", name);
        }
    }
    format!("hackrf error {rc}")
}

fn error_text(lib: &Libhackrf, rc: c_int) -> String {
    error_text_with(lib.hackrf_error_name, rc)
}

impl Libhackrf {
    fn load(path: &Path) -> Result<Self, String> {
        let (library, deps) = load_library_with_deps(path)?;
        let lib = &library;
        let hackrf_init: FnInit = get_required(lib, b"hackrf_init\0")?;
        let hackrf_device_list: FnDeviceList = get_required(lib, b"hackrf_device_list\0")?;
        let hackrf_device_list_open: FnDeviceListOpen = get_required(lib, b"hackrf_device_list_open\0")?;
        let hackrf_device_list_free: FnDeviceListFree = get_required(lib, b"hackrf_device_list_free\0")?;
        let hackrf_open_by_serial: FnOpenBySerial = get_required(lib, b"hackrf_open_by_serial\0")?;
        let hackrf_open: FnOpen = get_required(lib, b"hackrf_open\0")?;
        let hackrf_close: FnClose = get_required(lib, b"hackrf_close\0")?;
        let hackrf_start_rx: FnStartRx = get_required(lib, b"hackrf_start_rx\0")?;
        let hackrf_stop_rx: Option<FnStopRx> = get_optional(lib, b"hackrf_stop_rx\0");
        let hackrf_is_streaming: Option<FnIsStreaming> = get_optional(lib, b"hackrf_is_streaming\0");
        let hackrf_set_freq: FnSetFreq = get_required(lib, b"hackrf_set_freq\0")?;
        let hackrf_set_freq_explicit: Option<FnSetFreqExplicit> =
            get_optional(lib, b"hackrf_set_freq_explicit\0");
        let hackrf_set_sample_rate: FnSetSampleRate = get_required(lib, b"hackrf_set_sample_rate\0")?;
        let hackrf_set_baseband_filter_bandwidth: FnSetU32 =
            get_required(lib, b"hackrf_set_baseband_filter_bandwidth\0")?;
        let hackrf_set_amp_enable: FnSetU8 = get_required(lib, b"hackrf_set_amp_enable\0")?;
        let hackrf_set_lna_gain: FnSetU32 = get_required(lib, b"hackrf_set_lna_gain\0")?;
        let hackrf_set_vga_gain: FnSetU32 = get_required(lib, b"hackrf_set_vga_gain\0")?;
        let hackrf_set_antenna_enable: FnSetU8 = get_required(lib, b"hackrf_set_antenna_enable\0")?;
        let hackrf_board_id_read: FnBoardIdRead = get_required(lib, b"hackrf_board_id_read\0")?;
        let hackrf_version_string_read: FnVersionRead = get_required(lib, b"hackrf_version_string_read\0")?;
        let hackrf_error_name: FnName = get_required(lib, b"hackrf_error_name\0")?;
        let hackrf_board_id_name: FnName = get_required(lib, b"hackrf_board_id_name\0")?;
        let hackrf_get_transfer_buffer_size: Option<FnGetTransferBufferSize> =
            get_optional(lib, b"hackrf_get_transfer_buffer_size\0");

        // hackrf_init() is process-global, so it is called exactly once when
        // the library is first loaded (same as the Python module cache).
        let rc = unsafe { hackrf_init() };
        if rc != 0 {
            return Err(format!("hackrf_init failed: {}", error_text_with(hackrf_error_name, rc)));
        }
        Ok(Self {
            path: path.display().to_string(),
            _library: library,
            _deps: deps,
            hackrf_init,
            hackrf_device_list,
            hackrf_device_list_open,
            hackrf_device_list_free,
            hackrf_open_by_serial,
            hackrf_open,
            hackrf_close,
            hackrf_start_rx,
            hackrf_stop_rx,
            hackrf_is_streaming,
            hackrf_set_freq,
            hackrf_set_freq_explicit,
            hackrf_set_sample_rate,
            hackrf_set_baseband_filter_bandwidth,
            hackrf_set_amp_enable,
            hackrf_set_lna_gain,
            hackrf_set_vga_gain,
            hackrf_set_antenna_enable,
            hackrf_board_id_read,
            hackrf_version_string_read,
            hackrf_error_name,
            hackrf_board_id_name,
            hackrf_get_transfer_buffer_size,
        })
    }
}

fn load_lib() -> Result<Arc<Libhackrf>, String> {
    let mut cache = LIB_CACHE.lock().unwrap_or_else(|p| p.into_inner());
    if let Some(lib) = cache.as_ref() {
        return Ok(lib.clone());
    }
    let mut last_err: Option<String> = None;
    for candidate in libhackrf_candidates() {
        if candidate.is_absolute() && !candidate.is_file() {
            continue;
        }
        match Libhackrf::load(&candidate) {
            Ok(lib) => {
                let lib = Arc::new(lib);
                *cache = Some(lib.clone());
                return Ok(lib);
            }
            Err(e) => last_err = Some(e),
        }
    }
    Err(format!(
        "libhackrf not found (install libhackrf0/libhackrf or bundle libhackrf.dll); last error: {}",
        last_err.unwrap_or_else(|| "no candidates tried".to_string())
    ))
}

// ---------------------------------------------------------------------------
// Device discovery
// ---------------------------------------------------------------------------

/// One connected HackRF receiver reported by `hackrf_device_list()`.
#[derive(Clone, Debug, Serialize)]
pub struct HackrfDeviceInfo {
    pub index: i32,
    pub serial: String,
    pub board_id: i32,
}

struct ListGuard<'a> {
    lib: &'a Libhackrf,
    ptr: *mut HackrfDeviceList,
}

impl Drop for ListGuard<'_> {
    fn drop(&mut self) {
        if !self.ptr.is_null() {
            unsafe { (self.lib.hackrf_device_list_free)(self.ptr) };
        }
    }
}

unsafe fn list_entry_serial(d: &HackrfDeviceList, i: i32) -> String {
    if d.serial_numbers.is_null() {
        return String::new();
    }
    let raw = *d.serial_numbers.add(i as usize);
    if raw.is_null() {
        return String::new();
    }
    CStr::from_ptr(raw).to_string_lossy().trim().to_string()
}

unsafe fn list_entry_board_id(d: &HackrfDeviceList, i: i32) -> i32 {
    if d.usb_board_ids.is_null() {
        return 0;
    }
    *d.usb_board_ids.add(i as usize) as i32
}

fn device_list_items(lib: &Libhackrf) -> Vec<HackrfDeviceInfo> {
    let dl = unsafe { (lib.hackrf_device_list)() };
    if dl.is_null() {
        return Vec::new();
    }
    let guard = ListGuard { lib, ptr: dl };
    let mut out = Vec::new();
    unsafe {
        let d = &*guard.ptr;
        let count = d.devicecount.max(0);
        for i in 0..count {
            out.push(HackrfDeviceInfo {
                index: i,
                serial: list_entry_serial(d, i),
                board_id: list_entry_board_id(d, i),
            });
        }
    }
    out
}

fn board_name_of(lib: &Libhackrf, board_id: i32) -> String {
    unsafe {
        let raw = (lib.hackrf_board_id_name)(board_id);
        if !raw.is_null() {
            let name = CStr::from_ptr(raw).to_string_lossy();
            let name = name.trim();
            if !name.is_empty() {
                return name.to_string();
            }
        }
    }
    DEFAULT_BOARD_NAME.to_string()
}

/// Good name for a `hackrf_board_id` value (`"HackRF One"` when unknown).
pub fn board_name(board_id: i32) -> String {
    match load_lib() {
        Ok(lib) => board_name_of(&lib, board_id),
        Err(_) => DEFAULT_BOARD_NAME.to_string(),
    }
}

/// Connected HackRF receivers (empty if libhackrf is unavailable).
pub fn list_devices() -> Vec<HackrfDeviceInfo> {
    let Ok(lib) = load_lib() else {
        return Vec::new();
    };
    device_list_items(&lib)
}

/// Alias matching the Python function name.
pub fn list_hackrf_devices() -> Vec<HackrfDeviceInfo> {
    list_devices()
}

// ---------------------------------------------------------------------------
// RX ring buffer shared with the libhackrf callback
// ---------------------------------------------------------------------------

struct RxState {
    buf: VecDeque<u8>,
    closing: bool,
    fail: Option<String>,
}

struct RxShared {
    state: Mutex<RxState>,
    notify: Notify,
}

impl RxShared {
    fn new() -> Self {
        Self {
            state: Mutex::new(RxState {
                buf: VecDeque::new(),
                closing: false,
                fail: None,
            }),
            notify: Notify::new(),
        }
    }

    fn lock(&self) -> MutexGuard<'_, RxState> {
        self.state.lock().unwrap_or_else(|p| p.into_inner())
    }

    fn begin_open(&self) {
        let mut st = self.lock();
        st.closing = false;
        st.fail = None;
        st.buf.clear();
    }

    fn set_closing(&self, value: bool) {
        self.lock().closing = value;
    }

    fn is_closing(&self) -> bool {
        self.lock().closing
    }

    fn push(&self, data: &[u8]) {
        if data.is_empty() {
            return;
        }
        {
            let mut st = self.lock();
            if st.closing {
                return;
            }
            st.buf.extend(data.iter().copied());
            if st.buf.len() > RX_QUEUE_LIMIT {
                // Drop the oldest bytes when the DSP falls behind.  Drop an
                // even count so interleaved I/Q pairs stay aligned.
                let mut excess = st.buf.len() - RX_QUEUE_LIMIT;
                if excess % 2 != 0 {
                    excess += 1;
                }
                let excess = excess.min(st.buf.len());
                st.buf.drain(..excess);
            }
        }
        self.notify.notify_waiters();
    }

    fn set_fail(&self, message: String) {
        {
            let mut st = self.lock();
            if st.fail.is_none() {
                st.fail = Some(message);
            }
        }
        self.notify.notify_waiters();
    }

    fn fail(&self) -> Option<String> {
        self.lock().fail.clone()
    }

    fn clear(&self) -> usize {
        let mut st = self.lock();
        let n = st.buf.len();
        st.buf.clear();
        n
    }

    fn take_exact_if_ready(&self, need: usize) -> Option<Vec<u8>> {
        let mut st = self.lock();
        if st.buf.len() < need {
            return None;
        }
        Some(st.buf.drain(..need).collect())
    }
}

/// Async USB RX callback installed with `hackrf_start_rx`.  `transfer.rx_ctx`
/// holds a `*const RxShared` owned by the device for the whole streaming
/// session; libhackrf never calls other library functions from here.
extern "C" fn rx_callback(transfer: *mut HackrfTransfer) -> c_int {
    if transfer.is_null() {
        return 0;
    }
    let result = std::panic::catch_unwind(std::panic::AssertUnwindSafe(|| unsafe {
        let tr = &*transfer;
        if tr.rx_ctx.is_null() {
            return;
        }
        let rx = &*(tr.rx_ctx as *const RxShared);
        if rx.is_closing() {
            return;
        }
        let length = tr.valid_length;
        if length <= 0 || tr.buffer.is_null() {
            return;
        }
        let len = (length as usize).min(tr.buffer_length.max(0) as usize) & !1;
        if len == 0 {
            return;
        }
        rx.push(std::slice::from_raw_parts(tr.buffer, len));
    }));
    if result.is_err() {
        unsafe {
            let tr = &*transfer;
            if !tr.rx_ctx.is_null() {
                let rx = &*(tr.rx_ctx as *const RxShared);
                rx.set_fail("HackRF callback failed".to_string());
            }
        }
    }
    0
}

// ---------------------------------------------------------------------------
// Pure-Rust DSP (same algorithms as the RTL-TCP backend, HackRF flavour)
// ---------------------------------------------------------------------------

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

fn hanning(n: usize) -> Vec<f64> {
    if n <= 1 {
        return vec![1.0; n];
    }
    (0..n)
        .map(|k| 0.5 - 0.5 * (2.0 * PI * k as f64 / (n as f64 - 1.0)).cos())
        .collect()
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
        "blackman" => (0..n)
            .map(|k| 0.42 - 0.5 * x(k).cos() + 0.08 * (2.0 * x(k)).cos())
            .collect(),
        "blackman-harris-7" => {
            let coeffs = [
                0.27105140069342,
                0.43329793923448,
                0.21812299954311,
                0.06592544638803,
                0.01081174209837,
                0.00077658482522,
                0.00001388721735,
            ];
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
                0.35875 - 0.48829 * xx.cos() + 0.14128 * (2.0 * xx).cos()
                    - 0.01168 * (3.0 * xx).cos()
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

fn percentile_f64(values: &[f64], q: f64) -> f64 {
    percentile(values, q)
}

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

/// Causal FIR over complex IQ, returning `input.len()` samples.  The history
/// is zero-padded at the start, matching `np.convolve(tail + input, taps,
/// mode="valid")` with a zero-filled initial tail.
fn fir_complex_valid(tail: &mut Vec<Complex32>, taps_rev: &[f32], input: &[Complex32]) -> Vec<Complex32> {
    super::fastdecim::fir_complex_real_valid(tail, taps_rev, input)
}

fn fir_real_valid(tail: &mut Vec<f32>, taps_rev: &[f32], input: &[f32]) -> Vec<f32> {
    let order = taps_rev.len();
    if order == 0 || input.is_empty() {
        return Vec::new();
    }
    let keep = order - 1;
    let mut buf = Vec::with_capacity(keep + input.len());
    if tail.len() == keep {
        buf.extend_from_slice(tail);
    } else {
        buf.resize(keep, 0.0);
    }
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
    if keep == 0 {
        tail.clear();
    } else {
        let start = buf.len() - keep;
        *tail = buf[start..].to_vec();
    }
    out
}

struct Dsp {
    sample_rate: u32,
    freq: u64,
    mode: String,
    offset_hz: i64,
    bandwidth: Option<u32>,
    bins: usize,
    wf_avg: u32,
    wf_flatten: bool,
    filter_window: String,
    filter_order: i64,
    filter_audio: bool,
    deemph: f64,
    mix_phase: f64,
    iq_tail: Vec<Complex32>,
    decim_tail: Vec<Complex32>,
    base_tail: Vec<f32>,
    audio_tail: Vec<f32>,
    fused_tail: Vec<f32>,
    fused_pos: u64,
    avg_psd: Option<Vec<f64>>,
    filter_cache: HashMap<(i64, i64, i64, String), Vec<f32>>,
    audio_cache: HashMap<(i64, i64), Vec<f32>>,
    decim_phases: HashMap<usize, Vec<Vec<f32>>>,
    fast_key: Option<(f64, usize, f64, f64)>,
    fast_stages: Vec<FastStage>,
    last_spectrum_emit: Option<Instant>,
    spectrum_min_interval: f64,
    spectrum_chunk_index: usize,
    spectrum_emit_every: usize,
    last_noise_db: Option<f64>,
    /// "full" (audio + spectrum), "spectrum" (PSD + raw IQ only) or "skip".
    compute_mode: String,
}

impl Dsp {
    fn new(sample_rate: u32) -> Self {
        Self {
            sample_rate,
            freq: 0,
            mode: "nfm".into(),
            offset_hz: 0,
            bandwidth: None,
            bins: SPECTRUM_BINS,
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
            fused_tail: Vec::new(),
            fused_pos: 0,
            avg_psd: None,
            filter_cache: HashMap::new(),
            audio_cache: HashMap::new(),
            decim_phases: HashMap::new(),
            fast_key: None,
            fast_stages: Vec::new(),
            last_spectrum_emit: None,
            spectrum_min_interval: SPECTRUM_MIN_INTERVAL,
            spectrum_chunk_index: 0,
            spectrum_emit_every: SPECTRUM_EVERY,
            last_noise_db: None,
            compute_mode: "full".into(),
        }
    }

    /// Port of `RtltcpDevice.set_compute_mode` as used by HackrfDevice.
    fn set_compute_mode(&mut self, mode: &str) {
        let value = match mode.trim().to_ascii_lowercase().as_str() {
            "spectrum" => "spectrum",
            "skip" => "skip",
            _ => "full",
        };
        if self.compute_mode == value {
            return;
        }
        self.compute_mode = value.to_string();
        if value == "full" {
            self.reset_iq_state();
            for stage in self.fast_stages.iter_mut() {
                stage.reset();
            }
        }
    }

    fn effective_bandwidth(&self) -> u32 {
        self.bandwidth.unwrap_or_else(|| default_bandwidth(&self.mode))
    }

    fn effective_order(&self) -> usize {
        let mut order = self.filter_order;
        if order <= 0 {
            order = if self.mode == "wfm" { 250 } else { 1000 };
        }
        order.clamp(31, 4096) as usize
    }

    /// `_reset_spectrum_filters`: forget the tracked temporal PSD average.
    fn reset_filters(&mut self) {
        self.avg_psd = None;
    }

    /// `_reset_iq_state`: drop all streaming DSP history (used on retune,
    /// close and sample-rate changes).
    fn reset_iq_state(&mut self) {
        self.iq_tail.clear();
        self.decim_tail.clear();
        self.base_tail.clear();
        self.audio_tail.clear();
        self.fused_tail.clear();
        self.fused_pos = 0;
        self.mix_phase = 0.0;
        self.spectrum_chunk_index = 0;
    }

    fn filter_taps(&mut self, cutoff_hz: f64, rate: f64) -> Vec<f32> {
        let cutoff = cutoff_hz.max(500.0).min(rate * 0.45);
        let order = self.effective_order();
        let window = self.filter_window.clone();
        let key = (
            (cutoff / 50.0).round() as i64,
            rate.round() as i64,
            order as i64,
            window.clone(),
        );
        if let Some(t) = self.filter_cache.get(&key) {
            return t.clone();
        }
        let fc = key.0 as f64 * 50.0 / rate;
        let n = order;
        let w = window_values(&window, n);
        let mut taps: Vec<f32> = (0..n)
            .map(|i| {
                (2.0 * fc * sinc(2.0 * fc * (i as f64 - (n as f64 - 1.0) / 2.0)) * w[i]) as f32
            })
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
            .map(|i| {
                (2.0 * fc * sinc(2.0 * fc * (i as f64 - (n as f64 - 1.0) / 2.0)) * w[i]) as f32
            })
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

    fn decimate(&mut self, iq: &[Complex32], offset: f64) -> (Vec<Complex32>, f64) {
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
                    stages.push(FastStage::new(
                        stage_sr,
                        factor,
                        fc,
                        if i == 0 { offset } else { 0.0 },
                    ));
                    stage_sr /= factor as f64;
                }
                self.fast_stages = stages;
                self.fast_key = Some(key);
            }
            let mut out: Vec<Complex32> = Vec::new();
            let mut cur_sr = sr;
            let mut first = true;
            for (i, stage) in self.fast_stages.iter_mut().enumerate() {
                let next = stage.process(if first { iq } else { &out });
                first = false;
                out = next;
                cur_sr /= stage.factor() as f64;
                if i == 0 && offset != 0.0 {
                    mix_residual(&mut out, cur_sr, offset, &mut self.mix_phase);
                }
            }
            return (out, sr / ratio as f64);
        }
        let phases = self.decim_phases.entry(ratio).or_insert_with(|| {
            let cutoff = 105_000.0f64.min((sr / ratio as f64) * 0.45);
            let fc = cutoff / sr;
            let length = ratio * DECIM_TAPS_PER_PHASE;
            let w = kaiser(length, 9.0);
            let mut h: Vec<f64> = (0..length)
                .map(|i| {
                    2.0 * fc
                        * sinc(2.0 * fc * (i as f64 - (length as f64 - 1.0) / 2.0))
                        * w[i]
                })
                .collect();
            let sum: f64 = h.iter().sum();
            let sum = if sum.abs() < 1e-12 { 1e-12 } else { sum };
            for v in h.iter_mut() {
                *v /= sum;
            }
            (0..ratio)
                .map(|p| h[p..].iter().step_by(ratio).map(|v| *v as f32).collect())
                .collect()
        });
        let total_taps = ratio * phases.iter().map(|p| p.len()).max().unwrap_or(0);
        let mut buf = Vec::with_capacity(self.decim_tail.len() + iq.len());
        buf.extend_from_slice(&self.decim_tail);
        buf.extend_from_slice(iq);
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
        if sr < FAST_DECIM_MIN_SR || offset == 0.0 {
            if offset != 0.0 {
                let mut data = iq.to_vec();
                mix_iq(&mut data, sr, offset, &mut self.mix_phase);
                return self.decimate(&data, 0.0);
            }
            return self.decimate(iq, 0.0);
        }
        self.decimate(iq, offset)
    }

    /// Welch panorama + tracked noise floor.  HackRF is zero-IF, so each FFT
    /// segment has its complex mean removed and the residual LO-leakage bins
    /// around the centre are interpolated from their neighbours.
    fn spectrum(&mut self, iq: &[Complex32]) -> Option<(Vec<u8>, Option<f64>, Vec<f32>)> {
        let n = self.bins;
        if n == 0 {
            return None;
        }
        let total_segments = iq.len() / n;
        if total_segments < 1 {
            return None;
        }
        let segments = total_segments.min(SPECTRUM_SEGMENTS);
        let win = hanning(n);
        let raw_cg = win.iter().sum::<f64>() / n as f64;
        let cg = if raw_cg.abs() < 1e-12 { 0.5 } else { raw_cg };
        let mut planner = FftPlanner::<f32>::new();
        let fft = planner.plan_fft_forward(n);
        let mut psd = vec![0.0f64; n];
        let mut buf = vec![Complex32::new(0.0, 0.0); n];
        let scale = n as f64 * cg;
        for seg in 0..segments {
            let data = &iq[seg * n..(seg + 1) * n];
            // Per-segment DC removal keeps the zero-IF centre flat even when
            // the LO leakage drifts between blocks.
            let mut mean_re = 0.0f64;
            let mut mean_im = 0.0f64;
            for c in data {
                mean_re += c.re as f64;
                mean_im += c.im as f64;
            }
            mean_re /= n as f64;
            mean_im /= n as f64;
            for k in 0..n {
                buf[k] = Complex32::new(data[k].re - mean_re as f32, data[k].im - mean_im as f32)
                    * win[k] as f32;
            }
            fft.process(&mut buf);
            for k in 0..n {
                let j = (k + n / 2) % n;
                let amp = (buf[k].norm() as f64) / scale;
                psd[j] += amp * amp;
            }
        }
        for v in psd.iter_mut() {
            *v /= segments as f64;
        }
        if n >= 16 {
            // Fill the residual LO-leakage bins from their neighbours so the
            // waterfall has no bright/dark stripe at the zero-IF centre.
            let c = n / 2;
            let lo_mean = 0.5 * (psd[c - 3] + psd[c - 2]);
            let hi_mean = 0.5 * (psd[c + 2] + psd[c + 3]);
            let fill = 0.5 * (lo_mean + hi_mean);
            for v in psd[c - 1..c + 2].iter_mut() {
                *v = fill;
            }
        }

        // Robust noise-density estimate: a low percentile of the bins ignores
        // signals (narrow or wideband) and measures the noise floor.
        let p_low = percentile_f64(&psd, 3.0);
        let noise_factor = win.iter().map(|w| w * w).sum::<f64>() / n as f64 / (cg * cg);
        let bandwidth = self.effective_bandwidth() as f64;
        // Welch averaging gives each bin a chi-square distribution with
        // df = 2*segments degrees of freedom; correct the 3rd percentile up to
        // the mean with the Wilson-Hilferty quantile approximation.
        let df = (2.0 * segments as f64).max(2.0);
        let z_low = -1.8807936081512509; // 3rd percentile of N(0, 1)
        let base_q = 1.0 - 2.0 / (9.0 * df) + z_low * (2.0 / (9.0 * df)).sqrt();
        let q_low = df * base_q * base_q * base_q;
        let noise_mean_bin = p_low * (df / q_low.max(1e-9));
        let noise_power =
            noise_mean_bin * (bandwidth * n as f64 / self.sample_rate as f64) / noise_factor.max(1e-9);
        let noise_db = Some(10.0 * (noise_power + 1e-18).log10());

        // Display PSD: optional temporal averaging reduces noise speckle.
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
        // Raw PSD (before flattening/normalisation) for multi-device stitching.
        let psd_db = db.clone();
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
        Some((pano, noise_db, psd_db))
    }

    /// Full demodulation of one DC-removed complex IQ block (`_demod_iq`).
    fn demod(&mut self, iq: &[Complex32]) -> AudioChunk {
        let sr = self.sample_rate as f64;
        if self.compute_mode == "skip" {
            return AudioChunk { pcm: Vec::new(), rssi: -100.0, ts: now_ts(), ..Default::default() };
        }
        let mut spectrum: Vec<u8> = Vec::new();
        let noise_db: Option<f64>;
        let mut psd_db: Option<Vec<f32>> = None;
        let interval = self.spectrum_emit_every.max(1);
        let mut due = true;
        if interval > 1 {
            due = self.spectrum_chunk_index % interval == 0;
            self.spectrum_chunk_index = (self.spectrum_chunk_index + 1) % interval;
        }
        if due && self.spectrum_min_interval > 0.0 {
            // USB transfers arrive in bursts; pace waterfall rows by wall time
            // instead of chunk count so the waterfall cadence stays smooth.
            let now = Instant::now();
            match self.last_spectrum_emit {
                Some(last) if now.duration_since(last).as_secs_f64() < self.spectrum_min_interval => {
                    due = false;
                }
                _ => self.last_spectrum_emit = Some(now),
            }
        }
        if due {
            match self.spectrum(iq) {
                Some((pano, nd, psd)) => {
                    spectrum = pano;
                    noise_db = nd;
                    psd_db = Some(psd);
                }
                None => {
                    spectrum = Vec::new();
                    noise_db = None;
                    psd_db = None;
                }
            }
            self.last_noise_db = noise_db;
        } else {
            noise_db = self.last_noise_db;
        }
        let spectrum_bins = if spectrum.is_empty() { 0 } else { self.bins };
        if self.compute_mode == "spectrum" {
            let power = super::fastdecim::mean_power(iq);
            let rssi = 10.0 * (power + 1e-12).log10();
            return AudioChunk {
                pcm: Vec::new(),
                rssi,
                ts: now_ts(),
                spectrum: if spectrum.is_empty() { None } else { Some(spectrum) },
                spectrum_bins,
                spectrum_span_hz: sr,
                noise_db,
                psd_db,
                psd_span_hz: sr,
                ..Default::default()
            };
        }

        // Software VFO + decimation (the fast high-rate path folds the VFO
        // offset into the first decimation stage filter).
        let (mut iq_dec, work_rate) = self.downconvert_decimate(iq);
        let bandwidth = self.effective_bandwidth();
        let cutoff = bandwidth as f64 / 2.0;
        let fresh_filter = self.iq_tail.is_empty();
        if cutoff < work_rate * 0.44 {
            let taps = self.filter_taps(cutoff, work_rate);
            let taps_rev: Vec<f32> = taps.iter().rev().cloned().collect();
            iq_dec = fir_complex_valid(&mut self.iq_tail, &taps_rev, &iq_dec);
        }
        if fresh_filter {
            self.base_tail.clear();
            self.fused_pos = 0;
        }
        let power = if iq_dec.is_empty() {
            0.0
        } else {
            iq_dec
                .iter()
                .map(|c| c.re * c.re + c.im * c.im)
                .sum::<f32>() as f64
                / iq_dec.len() as f64
        };
        let rssi = 10.0 * (power + 1e-12).log10();
        let ts = now_ts();
        if is_digital(&self.mode) {
            // Digital modes need the FM discriminator waveform, not voice.
            let disc = self.discriminator_pcm(&iq_dec, work_rate);
            return AudioChunk {
                pcm: Vec::new(),
                rssi,
                ts,
                spectrum: if spectrum.is_empty() { None } else { Some(spectrum) },
                spectrum_bins,
                spectrum_span_hz: sr,
                noise_db,
                digital_pcm: Some(disc),
                digital_mode: Some(self.mode.clone()),
                psd_db,
                psd_span_hz: sr,
                ..Default::default()
            };
        }
        let n = iq_dec.len();
        let mut base: Vec<f32> = Vec::with_capacity(n.saturating_sub(1));
        match self.mode.as_str() {
            "wfm" => {
                // Wideband FM: instantaneous frequency, scaled to +-1 for 75 kHz.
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
            // Fused audio low-pass + decimation: evaluate the FIR only at the
            // kept 16 kHz output positions.
            let acut = (bandwidth as f64 * 0.45).clamp(2700.0, 7200.0);
            let taps = self.audio_taps(acut, work_rate);
            let taps_rev: Vec<f32> = taps.iter().rev().cloned().collect();
            let order = taps_rev.len();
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
                pcm: Vec::new(),
                rssi,
                ts,
                spectrum: if spectrum.is_empty() { None } else { Some(spectrum) },
                spectrum_bins,
                spectrum_span_hz: sr,
                noise_db,
                psd_db,
                psd_span_hz: sr,
                ..Default::default()
            };
        }
        let mean = audio.iter().sum::<f32>() / audio.len() as f32;
        for v in audio.iter_mut() {
            *v -= mean;
        }
        if self.mode == "wfm" {
            // Undo 50 us pre-emphasis with a one-pole low-pass; the state is
            // kept between blocks for continuity.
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
            spectrum_bins,
            spectrum_span_hz: sr,
            noise_db,
            psd_db,
            psd_span_hz: sr,
            ..Default::default()
        }
    }

    /// FM discriminator audio at 48 kHz PCM16LE (16 kHz base upsampled x3).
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
        if src_n < 1 {
            return Vec::new();
        }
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

    /// Convert one raw int8 interleaved IQ block, remove the block complex
    /// mean (zero-IF LO null), demodulate, and attach optional raw outputs.
    fn process(&mut self, raw: &[u8], want_iq_cu8: bool, wideband: bool) -> Option<AudioChunk> {
        let n = raw.len() / 2;
        if n == 0 {
            return None;
        }
        let mut iq: Vec<Complex32> = Vec::with_capacity(n);
        let mut sum_re = 0.0f64;
        let mut sum_im = 0.0f64;
        for c in raw[..n * 2].chunks_exact(2) {
            let re = (c[0] as i8) as f32 / ADC_SCALE;
            let im = (c[1] as i8) as f32 / ADC_SCALE;
            sum_re += re as f64;
            sum_im += im as f64;
            iq.push(Complex32::new(re, im));
        }
        let mean = Complex32::new((sum_re / n as f64) as f32, (sum_im / n as f64) as f32);
        for s in iq.iter_mut() {
            *s -= mean;
        }
        let full_mode = self.compute_mode == "full";
        let mut chunk = self.demod(&iq);
        if wideband {
            // In spectrum/skip mode the full-rate demodulator does not consume
            // the block, so hand it to the wideband scanner without copying.
            let raw = if full_mode { Arc::new(iq.clone()) } else { Arc::new(iq) };
            chunk.raw_iq = Some(raw);
            chunk.raw_iq_scale = 1.0;
        }
        if want_iq_cu8 {
            chunk.iq_cu8 = Some(signed_to_cu8(raw));
        }
        Some(chunk)
    }
}

/// Signed int8 interleaved IQ -> offset-binary cu8 (byte ^ 0x80).
fn signed_to_cu8(raw: &[u8]) -> Vec<u8> {
    let n = raw.len() & !1;
    raw[..n].iter().map(|b| *b ^ 0x80).collect()
}

// ---------------------------------------------------------------------------
// Gain / rate helpers
// ---------------------------------------------------------------------------

/// Map UI 0..50 dB to (LNA dB 0..40 step 8, VGA dB 0..62 step 2, RF amp 0/1).
fn gain_values(db: Option<f64>) -> (u32, u32, u8) {
    let Some(db) = db else {
        // No AGC on HackRF: a robust high-gain default (48 dB total).
        return (24, 24, 0);
    };
    let target = db.clamp(0.0, 50.0);
    let lna = ((target / 8.0).floor() as i64 * 8).clamp(0, 40) as u32;
    let remainder = (target - lna as f64).max(0.0);
    // Python's round() is banker's rounding; keep the exact step mapping.
    let vga = ((remainder / 2.0).round_ties_even() as i64 * 2).clamp(0, 62);
    (lna, vga as u32, 0)
}

fn normalize_rate(hz: u32) -> u32 {
    hz.clamp(MIN_SAMPLE_RATE, MAX_SAMPLE_RATE)
}

fn chunk_samples_for(rate: u32) -> usize {
    // ~16 ms of IQ samples, rounded to 1024-sample boundaries (minimum 4096).
    let blocks = (rate as f64 * CHUNK_SECONDS / 1024.0).round_ties_even() as i64;
    ((blocks * 1024).max(4096)) as usize
}

fn chunk_bytes_for(rate: u32) -> usize {
    chunk_samples_for(rate) * 2
}

fn round1(v: f64) -> f64 {
    (v * 10.0).round() / 10.0
}

// ---------------------------------------------------------------------------
// Device state
// ---------------------------------------------------------------------------

/// Copyable wrapper for the opaque `hackrf_device*` handle.
#[derive(Clone, Copy)]
struct DevHandle(HackrfDevicePtr);
unsafe impl Send for DevHandle {}
unsafe impl Sync for DevHandle {}

#[derive(Default)]
struct LibState {
    lib: Option<Arc<Libhackrf>>,
    handle: Option<DevHandle>,
    streaming: bool,
}

fn apply_gain_to(
    lib: &Libhackrf,
    handle: HackrfDevicePtr,
    lna: u32,
    vga: u32,
    amp: bool,
) -> Result<(), String> {
    let amp = if amp { 1 } else { 0 };
    let rc = unsafe { (lib.hackrf_set_amp_enable)(handle, amp) };
    if rc != 0 {
        return Err(format!("HackRF gain setup failed: {}", error_text(lib, rc)));
    }
    let rc = unsafe { (lib.hackrf_set_lna_gain)(handle, lna) };
    if rc != 0 {
        return Err(format!("HackRF gain setup failed: {}", error_text(lib, rc)));
    }
    let rc = unsafe { (lib.hackrf_set_vga_gain)(handle, vga) };
    if rc != 0 {
        return Err(format!("HackRF gain setup failed: {}", error_text(lib, rc)));
    }
    Ok(())
}

/// Stop streaming (if active) and close the handle.  Caller holds the
/// `lib_state` lock; the lock is released only after the device is closed.
fn close_locked(lib: &Libhackrf, st: &mut LibState) {
    if let Some(handle) = st.handle.take() {
        if st.streaming {
            if let Some(stop) = lib.hackrf_stop_rx {
                unsafe {
                    let _ = stop(handle.0);
                }
            }
        }
        unsafe {
            let _ = (lib.hackrf_close)(handle.0);
        }
    }
    st.streaming = false;
    st.lib = None;
}

struct Inner {
    info: Mutex<SdrInfo>,
    serial: Mutex<String>,
    gain_db: Mutex<Option<f64>>,
    /// Current hardware stages: (LNA dB 0..40 step 8, VGA dB 0..62 step 2, AMP).
    gain_state: Mutex<(u32, u32, bool)>,
    bias_tee: AtomicBool,
    baseband_filter_hz: Mutex<Option<u32>>,
    lib_state: Mutex<LibState>,
    opened: AtomicBool,
    rx: Arc<RxShared>,
    dsp: Arc<Mutex<Dsp>>,
    chunk_bytes: AtomicUsize,
    sr_atomic: AtomicU64,
    last_error: Mutex<String>,
    want_iq_cu8: AtomicBool,
    wideband_iq: AtomicBool,
}

impl Inner {
    fn new(serial: &str, sample_rate: u32, dev_id: &str, gain: Option<f64>) -> Self {
        let base_rate = if sample_rate == 0 {
            DEFAULT_SAMPLE_RATE
        } else {
            sample_rate
        };
        let rate = normalize_rate(base_rate);
        let id = if dev_id.trim().is_empty() { DEFAULT_DEV_ID } else { dev_id.trim() };
        let (init_lna, init_vga, init_amp) = gain_values(gain);
        let info = SdrInfo {
            id: id.to_string(),
            name: DEFAULT_BOARD_NAME.to_string(),
            driver: DRIVER_ID.to_string(),
            min_freq: MIN_FREQ,
            max_freq: MAX_FREQ,
            sample_rate: rate as u64,
            connected: false,
            tuner: DEFAULT_BOARD_NAME.to_string(),
            max_sample_rate: MAX_SAMPLE_RATE as u64,
            gain_db: gain.map(round1),
        };
        Self {
            info: Mutex::new(info),
            serial: Mutex::new(serial.trim().to_string()),
            gain_db: Mutex::new(gain),
            gain_state: Mutex::new((init_lna, init_vga, init_amp != 0)),
            bias_tee: AtomicBool::new(false),
            baseband_filter_hz: Mutex::new(None),
            lib_state: Mutex::new(LibState::default()),
            opened: AtomicBool::new(false),
            rx: Arc::new(RxShared::new()),
            dsp: Arc::new(Mutex::new(Dsp::new(rate))),
            chunk_bytes: AtomicUsize::new(chunk_bytes_for(rate)),
            sr_atomic: AtomicU64::new(rate as u64),
            last_error: Mutex::new(String::new()),
            want_iq_cu8: AtomicBool::new(false),
            wideband_iq: AtomicBool::new(false),
        }
    }

    fn rate(&self) -> u32 {
        self.sr_atomic.load(Ordering::Relaxed) as u32
    }

    fn has_handle(&self) -> bool {
        self.lib_state.lock().unwrap_or_else(|p| p.into_inner()).handle.is_some()
    }

    /// Update `sample_rate`, framing sizes and `info` for a new IQ rate.
    fn apply_rate_metadata(&self, rate: u32) {
        let rate = normalize_rate(rate);
        self.sr_atomic.store(rate as u64, Ordering::Relaxed);
        self.chunk_bytes.store(chunk_bytes_for(rate), Ordering::Relaxed);
        {
            let mut dsp = self.dsp.lock().unwrap_or_else(|p| p.into_inner());
            dsp.sample_rate = rate;
        }
        {
            let mut info = self.info.lock().unwrap_or_else(|p| p.into_inner());
            info.sample_rate = rate as u64;
            info.max_sample_rate = MAX_SAMPLE_RATE as u64;
        }
    }

    fn open_sync(&self) -> Result<(), String> {
        let lib = load_lib()?;
        let serial_filter = self.serial.lock().unwrap_or_else(|p| p.into_inner()).clone();
        let mut st = self.lib_state.lock().unwrap_or_else(|p| p.into_inner());
        if st.handle.is_some() {
            // Close a stale handle from an interrupted session before reopening.
            if let Some(old) = st.lib.clone() {
                close_locked(&old, &mut st);
            } else {
                st.handle = None;
                st.streaming = false;
            }
        }

        let handle: HackrfDevicePtr;
        let chosen_serial: String;
        {
            let dl = unsafe { (lib.hackrf_device_list)() };
            if dl.is_null() {
                return Err("No HackRF SDR device found (USB 1d50:6089)".to_string());
            }
            let guard = ListGuard { lib: &lib, ptr: dl };
            let count = unsafe { (*dl).devicecount }.max(0);
            if count <= 0 {
                return Err("No HackRF SDR device found (USB 1d50:6089)".to_string());
            }
            let mut chosen_idx: i32 = -1;
            let mut serial = String::new();
            for i in 0..count {
                let entry_serial = unsafe { list_entry_serial(&*dl, i) };
                if !serial_filter.is_empty() && !entry_serial.eq_ignore_ascii_case(&serial_filter) {
                    continue;
                }
                chosen_idx = i;
                serial = entry_serial;
                break;
            }
            if chosen_idx < 0 {
                return Err(format!("HackRF SDR with serial {:?} not found", serial_filter));
            }
            let mut h: HackrfDevicePtr = ptr::null_mut();
            let rc = unsafe { (lib.hackrf_device_list_open)(dl, chosen_idx, &mut h) };
            drop(guard);
            if rc != 0 || h.is_null() {
                return Err(format!("HackRF open failed: {}", error_text(&lib, rc)));
            }
            handle = h;
            chosen_serial = serial;
        }

        st.lib = Some(lib.clone());
        st.handle = Some(DevHandle(handle));
        st.streaming = false;
        self.opened.store(false, Ordering::SeqCst);

        let res: Result<(), String> = (|| {
            // Board name and firmware version (best effort, like Python).
            let mut board_id: u8 = BOARD_ID_UNDETECTED;
            let rc = unsafe { (lib.hackrf_board_id_read)(handle, &mut board_id) };
            if rc != 0 {
                board_id = BOARD_ID_UNDETECTED;
            }
            let board = board_name_of(&lib, board_id as i32);
            let mut version = [0 as c_char; 128];
            let fw = {
                let rc = unsafe { (lib.hackrf_version_string_read)(handle, version.as_mut_ptr(), 127) };
                if rc == 0 {
                    unsafe { CStr::from_ptr(version.as_ptr()) }
                        .to_string_lossy()
                        .trim()
                        .to_string()
                } else {
                    String::new()
                }
            };
            let serial = {
                let mut slot = self.serial.lock().unwrap_or_else(|p| p.into_inner());
                if !chosen_serial.is_empty() {
                    *slot = chosen_serial.clone();
                }
                slot.clone()
            };
            {
                let mut info = self.info.lock().unwrap_or_else(|p| p.into_inner());
                if !serial.is_empty() {
                    info.id = format!("hackrf-{serial}");
                }
                info.name = if !serial.is_empty() {
                    format!("{board} {serial}").trim().to_string()
                } else {
                    board.clone()
                };
                info.tuner = board.clone();
                info.driver = DRIVER_ID.to_string();
                info.min_freq = MIN_FREQ;
                info.max_freq = MAX_FREQ;
                info.max_sample_rate = MAX_SAMPLE_RATE as u64;
            }
            let rate = self.rate();
            self.apply_rate_metadata(rate);

            let bias = self.bias_tee.load(Ordering::SeqCst);
            let _ = unsafe {
                (lib.hackrf_set_antenna_enable)(handle, if bias { 1 } else { 0 })
            };

            let rc = unsafe { (lib.hackrf_set_sample_rate)(handle, rate as f64) };
            if rc != 0 {
                return Err(format!("HackRF set sample rate failed: {}", error_text(&lib, rc)));
            }
            let manual_filter = *self
                .baseband_filter_hz
                .lock()
                .unwrap_or_else(|e| e.into_inner());
            if let Some(hz) = manual_filter {
                let rc = unsafe { (lib.hackrf_set_baseband_filter_bandwidth)(handle, hz) };
                if rc != 0 {
                    return Err(format!(
                        "HackRF baseband filter setup failed: {}",
                        error_text(&lib, rc)
                    ));
                }
            }
            let freq = {
                let dsp = self.dsp.lock().unwrap_or_else(|p| p.into_inner());
                let f = dsp.freq;
                drop(dsp);
                if f == 0 { DEFAULT_FREQ } else { f }
            };
            let rc = unsafe { (lib.hackrf_set_freq)(handle, freq) };
            if rc != 0 {
                return Err(format!("HackRF set freq failed: {}", error_text(&lib, rc)));
            }
            {
                let mut dsp = self.dsp.lock().unwrap_or_else(|p| p.into_inner());
                dsp.freq = freq;
            }
            let (lna, vga, amp) = *self.gain_state.lock().unwrap_or_else(|p| p.into_inner());
            apply_gain_to(&lib, handle, lna, vga, amp)?;
            {
                let gain = *self.gain_db.lock().unwrap_or_else(|p| p.into_inner());
                let mut info = self.info.lock().unwrap_or_else(|p| p.into_inner());
                info.gain_db = gain.map(round1);
            }

            // Start RX streaming.  `rx_ctx` points at this device's RxShared,
            // which stays alive until stop_rx returns (close/Drop).
            let rx_ctx = Arc::as_ptr(&self.rx) as *mut c_void;
            let rc = unsafe { (lib.hackrf_start_rx)(handle, rx_callback, rx_ctx) };
            if rc != 0 {
                return Err(format!("HackRF start RX failed: {}", error_text(&lib, rc)));
            }
            st.streaming = true;
            self.opened.store(true, Ordering::SeqCst);
            {
                let mut info = self.info.lock().unwrap_or_else(|p| p.into_inner());
                info.connected = true;
            }
            let name = self
                .info
                .lock()
                .unwrap_or_else(|p| p.into_inner())
                .name
                .clone();
            eprintln!(
                "[tuners] connected to HackRF: {} (fw {}, serial {}, {:.3} MS/s, {})",
                name,
                if fw.is_empty() { "?" } else { fw.as_str() },
                serial,
                rate as f64 / 1e6,
                lib.path
            );
            Ok(())
        })();

        if let Err(e) = res {
            self.opened.store(false, Ordering::SeqCst);
            close_locked(&lib, &mut st);
            drop(st);
            self.info.lock().unwrap_or_else(|p| p.into_inner()).connected = false;
            return Err(e);
        }
        Ok(())
    }

    fn close_sync(&self) {
        let mut st = self.lib_state.lock().unwrap_or_else(|p| p.into_inner());
        if let Some(lib) = st.lib.clone() {
            close_locked(&lib, &mut st);
        } else {
            st.handle = None;
            st.streaming = false;
        }
        drop(st);
        self.opened.store(false, Ordering::SeqCst);
        self.rx.clear();
    }

    fn apply_gain_sync(&self) -> Result<(), String> {
        let (lna, vga, amp) = *self.gain_state.lock().unwrap_or_else(|p| p.into_inner());
        let st = self.lib_state.lock().unwrap_or_else(|p| p.into_inner());
        let (Some(lib), Some(handle)) = (st.lib.as_ref(), st.handle) else {
            return Ok(());
        };
        apply_gain_to(lib, handle.0, lna, vga, amp)
    }

    fn hw_set_freq(&self, freq: u64) -> Result<(), String> {
        let st = self.lib_state.lock().unwrap_or_else(|p| p.into_inner());
        let (Some(lib), Some(handle)) = (st.lib.as_ref(), st.handle) else {
            return Ok(());
        };
        let rc = unsafe { (lib.hackrf_set_freq)(handle.0, freq) };
        if rc != 0 {
            return Err(format!("HackRF set freq failed: {}", error_text(lib, rc)));
        }
        Ok(())
    }

    fn hw_set_sample_rate(&self, target: u32) -> Result<(), String> {
        let st = self.lib_state.lock().unwrap_or_else(|p| p.into_inner());
        let (Some(lib), Some(handle)) = (st.lib.as_ref(), st.handle) else {
            return Ok(());
        };
        let rc = unsafe { (lib.hackrf_set_sample_rate)(handle.0, target as f64) };
        if rc != 0 {
            return Err(format!(
                "HackRF rejected rate {target}: {}",
                error_text(lib, rc)
            ));
        }
        let manual_filter = *self
            .baseband_filter_hz
            .lock()
            .unwrap_or_else(|e| e.into_inner());
        if let Some(hz) = manual_filter {
            let rc = unsafe { (lib.hackrf_set_baseband_filter_bandwidth)(handle.0, hz) };
            if rc != 0 {
                return Err(format!(
                    "HackRF baseband filter setup failed: {}",
                    error_text(lib, rc)
                ));
            }
        }
        Ok(())
    }

    fn apply_hardware_options_sync(&self, restore_auto_filter: bool) -> Result<(), String> {
        let st = self.lib_state.lock().unwrap_or_else(|p| p.into_inner());
        let (Some(lib), Some(handle)) = (st.lib.as_ref(), st.handle) else {
            return Ok(());
        };
        let bias = self.bias_tee.load(Ordering::SeqCst);
        let rc = unsafe {
            (lib.hackrf_set_antenna_enable)(handle.0, if bias { 1 } else { 0 })
        };
        if rc != 0 {
            return Err(format!(
                "HackRF bias-tee setup failed: {}",
                error_text(lib, rc)
            ));
        }
        let manual_filter = *self
            .baseband_filter_hz
            .lock()
            .unwrap_or_else(|e| e.into_inner());
        if let Some(hz) = manual_filter {
            let rc = unsafe { (lib.hackrf_set_baseband_filter_bandwidth)(handle.0, hz) };
            if rc != 0 {
                return Err(format!(
                    "HackRF baseband filter setup failed: {}",
                    error_text(lib, rc)
                ));
            }
        } else if restore_auto_filter {
            let rate = self.rate() as f64;
            let rc = unsafe { (lib.hackrf_set_sample_rate)(handle.0, rate) };
            if rc != 0 {
                return Err(format!(
                    "HackRF auto filter restore failed: {}",
                    error_text(lib, rc)
                ));
            }
        }
        Ok(())
    }

    /// Wait for `chunk_bytes` of raw IQ from the RX callback ring buffer.
    /// Raises on stream failure, closed device or a 1 s timeout.
    async fn take_raw_chunk(&self) -> Result<Vec<u8>, String> {
        let need = self.chunk_bytes.load(Ordering::Relaxed);
        loop {
            if let Some(fail) = self.rx.fail() {
                return Err(fail);
            }
            if !self.opened.load(Ordering::SeqCst) || !self.has_handle() {
                return Err("HackRF device is not open".to_string());
            }
            let notified = self.rx.notify.notified();
            tokio::pin!(notified);
            // Register the waiter before checking the queue so a callback that
            // pushes right after the check cannot be missed.
            notified.as_mut().enable();
            if let Some(data) = self.rx.take_exact_if_ready(need) {
                tokio::task::yield_now().await;
                return Ok(data);
            }
            match tokio::time::timeout(Duration::from_secs(1), notified).await {
                Ok(()) => {}
                Err(_) => {
                    if let Some(fail) = self.rx.fail() {
                        return Err(fail);
                    }
                    return Err("HackRF stream timeout".to_string());
                }
            }
        }
    }
}

impl Drop for Inner {
    fn drop(&mut self) {
        let mut st = self.lib_state.lock().unwrap_or_else(|p| p.into_inner());
        if let Some(lib) = st.lib.clone() {
            close_locked(&lib, &mut st);
        }
    }
}

/// HackRF One receiver via libhackrf (interleaved int8 I/Q).
#[derive(Clone)]
pub struct HackrfDevice {
    inner: Arc<Inner>,
}

impl HackrfDevice {
    /// Create a receiver that opens the first device with `serial` (or the
    /// first connected device when `serial` is empty).
    pub fn new(serial: &str, sample_rate: u32) -> Self {
        Self::with_options(serial, sample_rate, DEFAULT_DEV_ID, None)
    }

    /// Full constructor mirroring `HackrfDevice(dev_id, sample_rate, gain, serial)`.
    pub fn with_options(serial: &str, sample_rate: u32, dev_id: &str, gain: Option<f64>) -> Self {
        Self {
            inner: Arc::new(Inner::new(serial, sample_rate, dev_id, gain)),
        }
    }

    pub fn normalize_sample_rate(hz: u64) -> u32 {
        normalize_rate(hz.min(u32::MAX as u64) as u32)
    }

    /// Let the wideband scanner reuse this receiver's normalized IQ.
    pub fn set_wideband_iq_enabled(&self, enabled: bool) {
        self.inner.wideband_iq.store(enabled, Ordering::Relaxed);
    }

    /// Select how much DSP this receiver runs: "full", "spectrum" or "skip".
    pub fn set_compute_mode(&self, mode: &str) {
        self.inner.dsp.lock().unwrap_or_else(|e| e.into_inner()).set_compute_mode(mode);
    }
}

async fn run_blocking<F, T>(f: F) -> Result<T, String>
where
    F: FnOnce() -> T + Send + 'static,
    T: Send + 'static,
{
    match tokio::task::spawn_blocking(f).await {
        Ok(v) => Ok(v),
        Err(e) => Err(format!("HackRF worker failed: {e}")),
    }
}

#[async_trait]
impl SdrDevice for HackrfDevice {
    fn set_wideband_iq_enabled(&self, enabled: bool) {
        HackrfDevice::set_wideband_iq_enabled(self, enabled);
    }
    fn set_compute_mode(&self, mode: &str) {
        HackrfDevice::set_compute_mode(self, mode);
    }
    fn normalize_sample_rate(&self, hz: u32) -> u32 {
        HackrfDevice::normalize_sample_rate(hz as u64)
    }
    fn info(&self) -> SdrInfo {
        self.inner.info.lock().unwrap_or_else(|p| p.into_inner()).clone()
    }

    fn sample_rate(&self) -> u32 {
        self.inner.rate()
    }

    fn last_error(&self) -> String {
        self.inner.last_error.lock().unwrap_or_else(|p| p.into_inner()).clone()
    }

    async fn open(&self) -> Result<(), String> {
        if self.inner.opened.load(Ordering::SeqCst) && self.inner.has_handle() {
            return Ok(());
        }
        self.inner.rx.begin_open();
        {
            let mut dsp = self.inner.dsp.lock().unwrap_or_else(|p| p.into_inner());
            dsp.reset_iq_state();
        }
        let inner = self.inner.clone();
        let res = match run_blocking(move || inner.open_sync()).await {
            Ok(r) => r,
            Err(e) => Err(e),
        };
        if let Err(e) = res {
            let inner = self.inner.clone();
            let _ = run_blocking(move || inner.close_sync()).await;
            self.inner.opened.store(false, Ordering::SeqCst);
            self.inner
                .info
                .lock()
                .unwrap_or_else(|p| p.into_inner())
                .connected = false;
            *self.inner.last_error.lock().unwrap_or_else(|p| p.into_inner()) = e.clone();
            return Err(e);
        }
        self.inner.last_error.lock().unwrap_or_else(|p| p.into_inner()).clear();
        Ok(())
    }

    async fn close(&self) -> Result<(), String> {
        if self.inner.rx.is_closing() && !self.inner.has_handle() {
            return Ok(());
        }
        self.inner.rx.set_closing(true);
        {
            self.inner
                .info
                .lock()
                .unwrap_or_else(|p| p.into_inner())
                .connected = false;
            self.inner.opened.store(false, Ordering::SeqCst);
        }
        let inner = self.inner.clone();
        let _ = run_blocking(move || inner.close_sync()).await;
        self.inner.rx.set_closing(false);
        {
            let mut dsp = self.inner.dsp.lock().unwrap_or_else(|p| p.into_inner());
            dsp.freq = 0;
            dsp.offset_hz = 0;
            dsp.mix_phase = 0.0;
            dsp.reset_iq_state();
            dsp.reset_filters();
        }
        Ok(())
    }

    async fn tune(&self, freq: u64, mode: &str) -> Result<(), String> {
        let hw_change = {
            let mut dsp = self.inner.dsp.lock().unwrap_or_else(|p| p.into_inner());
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
            dsp.reset_iq_state();
            if changed {
                dsp.reset_filters();
            }
            changed
        };
        if hw_change {
            let inner = self.inner.clone();
            let res = match run_blocking(move || inner.hw_set_freq(freq)).await {
                Ok(r) => r,
                Err(e) => Err(e),
            };
            if let Err(e) = res {
                *self.inner.last_error.lock().unwrap_or_else(|p| p.into_inner()) = e.clone();
                return Err(e);
            }
        }
        Ok(())
    }

    async fn read(&self) -> Result<AudioChunk, String> {
        if !self.inner.opened.load(Ordering::SeqCst) {
            return Err("HackRF device is not open".to_string());
        }
        let raw = self.inner.take_raw_chunk().await?;
        if raw.len() < 2 {
            return Err("HackRF stream empty".to_string());
        }
        let want_iq = self.inner.want_iq_cu8.load(Ordering::Relaxed);
        let wideband = self.inner.wideband_iq.load(Ordering::Relaxed);
        let dsp = self.inner.dsp.clone();
        let chunk = run_blocking(move || {
            let mut guard = dsp.lock().unwrap_or_else(|p| p.into_inner());
            guard.process(&raw, want_iq, wideband)
        })
        .await?;
        chunk.ok_or_else(|| "HackRF stream empty".to_string())
    }

    async fn skip(&self) -> Result<(), String> {
        self.inner.rx.clear();
        tokio::time::sleep(Duration::from_millis(20)).await;
        Ok(())
    }

    async fn drain(&self) -> Result<usize, String> {
        let mut discarded = 0usize;
        let end = Instant::now() + Duration::from_millis(80);
        while Instant::now() < end {
            tokio::time::sleep(Duration::from_millis(8)).await;
            discarded += self.inner.rx.clear();
        }
        Ok(discarded)
    }

    fn set_spectrum_bins(&self, bins: usize) {
        if !(128..=4096).contains(&bins) || !bins.is_power_of_two() {
            return;
        }
        let mut dsp = self.inner.dsp.lock().unwrap_or_else(|p| p.into_inner());
        if bins != dsp.bins {
            dsp.bins = bins;
            dsp.reset_filters();
        }
    }

    fn set_waterfall_config(&self, avg: Option<u32>, flatten: Option<bool>) {
        let mut dsp = self.inner.dsp.lock().unwrap_or_else(|p| p.into_inner());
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
        let mut dsp = self.inner.dsp.lock().unwrap_or_else(|p| p.into_inner());
        if text.is_empty() || matches!(text.as_str(), "auto" | "0" | "none" | "off") {
            dsp.spectrum_emit_every = 1;
            dsp.spectrum_min_interval = SPECTRUM_MIN_INTERVAL;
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
        // intended chunk boundary instead of drifting to the next one.
        dsp.spectrum_min_interval = (1.0 / value - 0.006).max(0.010);
    }

    fn set_channel_filter(&self, window: Option<&str>, order: Option<i64>, audio: Option<bool>) {
        let mut dsp = self.inner.dsp.lock().unwrap_or_else(|p| p.into_inner());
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
        let mut dsp = self.inner.dsp.lock().unwrap_or_else(|p| p.into_inner());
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
        let limit = self.inner.rate() as f64 * 0.47;
        let value = (hz as f64).clamp(-limit, limit);
        let mut dsp = self.inner.dsp.lock().unwrap_or_else(|p| p.into_inner());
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
        let gain = match db {
            None => None,
            Some(value) => {
                if !value.is_finite() {
                    return false;
                }
                Some(value.clamp(0.0, 50.0))
            }
        };
        *self.inner.gain_db.lock().unwrap_or_else(|p| p.into_inner()) = gain;
        {
            let (lna, vga, amp) = gain_values(gain);
            *self.inner.gain_state.lock().unwrap_or_else(|p| p.into_inner()) =
                (lna, vga, amp != 0);
        }
        self.inner.info.lock().unwrap_or_else(|p| p.into_inner()).gain_db = gain.map(round1);
        if self.inner.opened.load(Ordering::SeqCst) && self.inner.has_handle() {
            let inner = self.inner.clone();
            let res = run_blocking(move || inner.apply_gain_sync()).await;
            match res {
                Ok(Ok(())) => {}
                Ok(Err(e)) => {
                    *self.inner.last_error.lock().unwrap_or_else(|p| p.into_inner()) = e;
                    return false;
                }
                Err(e) => {
                    *self.inner.last_error.lock().unwrap_or_else(|p| p.into_inner()) = e;
                    return false;
                }
            }
        }
        self.inner
            .dsp
            .lock()
            .unwrap_or_else(|p| p.into_inner())
            .reset_filters();
        true
    }

    fn hardware_options(&self) -> Option<Value> {
        let bias = self.inner.bias_tee.load(Ordering::SeqCst);
        let filter = *self
            .inner
            .baseband_filter_hz
            .lock()
            .unwrap_or_else(|e| e.into_inner());
        Some(json!({
            "bias_tee": bias,
            "bias_tee_supported": true,
            "baseband_filter_hz": filter,
            "baseband_filter_supported": true,
            "baseband_filter_choices": BASEBAND_FILTER_CHOICES,
        }))
    }

    async fn set_hardware_option(&self, key: &str, value: &Value) -> bool {
        let name = key.trim().to_ascii_lowercase();
        let mut restore_auto_filter = false;
        match name.as_str() {
            "bias_tee" => {
                let Some(parsed) = parse_option_bool(value) else {
                    return false;
                };
                self.inner.bias_tee.store(parsed, Ordering::SeqCst);
            }
            "baseband_filter_hz" => {
                let is_auto = value.is_null()
                    || value
                        .as_str()
                        .map(|s| matches!(s.trim().to_ascii_lowercase().as_str(), "" | "auto" | "0"))
                        .unwrap_or(false)
                    || value.as_f64().map(|v| v == 0.0).unwrap_or(false);
                if is_auto {
                    *self
                        .inner
                        .baseband_filter_hz
                        .lock()
                        .unwrap_or_else(|e| e.into_inner()) = None;
                    restore_auto_filter = true;
                } else {
                    let Some(raw) = parse_option_i64(value, 1_000_000, 30_000_000) else {
                        return false;
                    };
                    let chosen = *BASEBAND_FILTER_CHOICES
                        .iter()
                        .min_by_key(|hz| ((**hz as i64) - raw).abs())
                        .unwrap_or(&BASEBAND_FILTER_CHOICES[0]);
                    *self
                        .inner
                        .baseband_filter_hz
                        .lock()
                        .unwrap_or_else(|e| e.into_inner()) = Some(chosen);
                }
            }
            _ => return false,
        }
        if self.inner.opened.load(Ordering::SeqCst) && self.inner.has_handle() {
            let inner = self.inner.clone();
            let res = run_blocking(move || inner.apply_hardware_options_sync(restore_auto_filter)).await;
            match res {
                Ok(Ok(())) => {}
                Ok(Err(e)) => {
                    *self.inner.last_error.lock().unwrap_or_else(|p| p.into_inner()) = e;
                    return false;
                }
                Err(e) => {
                    *self.inner.last_error.lock().unwrap_or_else(|p| p.into_inner()) = e;
                    return false;
                }
            }
        }
        self.inner
            .dsp
            .lock()
            .unwrap_or_else(|p| p.into_inner())
            .reset_filters();
        true
    }

    fn gain_profile(&self) -> Option<GainProfile> {
        let (lna, vga, amp) = *self.inner.gain_state.lock().unwrap_or_else(|p| p.into_inner());
        Some(GainProfile {
            lna_db: lna as f64,
            vga_db: vga as f64,
            amp,
            lna_choices: vec![0.0, 8.0, 16.0, 24.0, 32.0, 40.0],
            vga_min: 0.0,
            vga_max: 62.0,
            vga_step: 2.0,
            vga_supported: true,
            amp_supported: true,
        })
    }

    async fn set_gain_profile(
        &self,
        lna_db: Option<f64>,
        vga_db: Option<f64>,
        amp: Option<bool>,
    ) -> bool {
        {
            let mut st = self.inner.gain_state.lock().unwrap_or_else(|p| p.into_inner());
            if let Some(value) = lna_db {
                if !value.is_finite() {
                    return false;
                }
                let steps = (value.clamp(0.0, 40.0) / 8.0).round_ties_even();
                st.0 = ((steps * 8.0) as i64).clamp(0, 40) as u32;
            }
            if let Some(value) = vga_db {
                if !value.is_finite() {
                    return false;
                }
                let steps = (value.clamp(0.0, 62.0) / 2.0).round_ties_even();
                st.1 = ((steps * 2.0) as i64).clamp(0, 62) as u32;
            }
            if let Some(value) = amp {
                st.2 = value;
            }
        }
        let (lna, vga, _) = *self.inner.gain_state.lock().unwrap_or_else(|p| p.into_inner());
        let total = (lna + vga) as f64;
        *self.inner.gain_db.lock().unwrap_or_else(|p| p.into_inner()) = Some(total);
        self.inner
            .info
            .lock()
            .unwrap_or_else(|p| p.into_inner())
            .gain_db = Some(round1(total));
        if self.inner.opened.load(Ordering::SeqCst) && self.inner.has_handle() {
            let inner = self.inner.clone();
            let res = run_blocking(move || inner.apply_gain_sync()).await;
            if let Ok(Err(e)) = res {
                *self.inner.last_error.lock().unwrap_or_else(|p| p.into_inner()) = e;
                return false;
            }
        }
        self.inner
            .dsp
            .lock()
            .unwrap_or_else(|p| p.into_inner())
            .reset_filters();
        true
    }

    async fn set_sample_rate(&self, hz: u32) -> bool {
        let target = normalize_rate(hz);
        if hz != target {
            return false;
        }
        {
            let cur_dsp = self
                .inner
                .dsp
                .lock()
                .unwrap_or_else(|p| p.into_inner())
                .sample_rate;
            let cur_info = self
                .inner
                .info
                .lock()
                .unwrap_or_else(|p| p.into_inner())
                .sample_rate;
            if target == cur_dsp && cur_info == target as u64 {
                return true;
            }
        }
        if !self.inner.opened.load(Ordering::SeqCst) || !self.inner.has_handle() {
            self.inner.apply_rate_metadata(target);
            let mut dsp = self.inner.dsp.lock().unwrap_or_else(|p| p.into_inner());
            dsp.reset_iq_state();
            dsp.filter_cache.clear();
            return true;
        }
        let inner = self.inner.clone();
        let res = match run_blocking(move || inner.hw_set_sample_rate(target)).await {
            Ok(r) => r,
            Err(e) => Err(e),
        };
        if let Err(e) = res {
            *self.inner.last_error.lock().unwrap_or_else(|p| p.into_inner()) = e;
            return false;
        }
        self.inner.apply_rate_metadata(target);
        {
            let mut dsp = self.inner.dsp.lock().unwrap_or_else(|p| p.into_inner());
            dsp.reset_iq_state();
            dsp.reset_filters();
            dsp.filter_cache.clear();
        }
        true
    }

    fn set_iq_recording_enabled(&self, enabled: bool) {
        self.inner.want_iq_cu8.store(enabled, Ordering::Relaxed);
    }
}

// ---------------------------------------------------------------------------
// Tests (pure helpers / offline DSP; no hardware required)
// ---------------------------------------------------------------------------

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn gain_mapping_matches_python() {
        assert_eq!(gain_values(None), (24, 24, 0));
        assert_eq!(gain_values(Some(0.0)), (0, 0, 0));
        assert_eq!(gain_values(Some(8.0)), (8, 0, 0));
        assert_eq!(gain_values(Some(20.0)), (16, 4, 0));
        assert_eq!(gain_values(Some(30.0)), (24, 6, 0));
        assert_eq!(gain_values(Some(50.0)), (40, 10, 0));
        // Python round(0.5) == 0 (banker's rounding) -> VGA stays 0.
        assert_eq!(gain_values(Some(1.0)), (0, 0, 0));
        assert_eq!(gain_values(Some(1.5)), (0, 2, 0));
        assert_eq!(gain_values(Some(75.0)), (40, 10, 0));
    }

    #[test]
    fn chunk_sizes_match_python() {
        // Python: max(4096, int(round(rate * 0.016 / 1024.0)) * 1024)
        assert_eq!(chunk_samples_for(2_000_000), 31 * 1024);
        assert_eq!(chunk_samples_for(8_000_000), 125 * 1024);
        assert_eq!(chunk_bytes_for(8_000_000), 256_000);
        // 312.5 and 187.5 round to even in Python.
        assert_eq!(chunk_samples_for(20_000_000), 312 * 1024);
        assert_eq!(chunk_samples_for(12_000_000), 188 * 1024);
    }

    #[test]
    fn signed_to_cu8_flips_sign_bit() {
        // Only whole IQ pairs are converted (odd trailing bytes are dropped).
        assert_eq!(signed_to_cu8(&[0x00, 0x80, 0x7f, 0x81, 0xff]), vec![0x80, 0x00, 0xff, 0x01]);
        assert_eq!(signed_to_cu8(&[0x00, 0x80]), vec![0x80, 0x00]);
        assert_eq!(signed_to_cu8(&[0x01]), Vec::<u8>::new());
    }

    #[test]
    fn fir_zero_pads_initial_history() {
        let mut tail: Vec<f32> = Vec::new();
        let input: Vec<f32> = (0..8).map(|i| i as f32).collect();
        let taps = [0.5f32, 0.5f32];
        let taps_rev: Vec<f32> = taps.iter().rev().cloned().collect();
        let out = fir_real_valid(&mut tail, &taps_rev, &input);
        assert_eq!(out.len(), input.len());
        assert_eq!(out[0], 0.0);
        assert_eq!(out[1], 0.5);
        assert_eq!(out[7], 6.5);
        assert_eq!(tail, vec![7.0f32]);
    }

    fn synth_iq(rate: f64, n: usize, tone_hz: f64, fm_dev: f64, fm_hz: f64) -> Vec<u8> {
        let mut out = Vec::with_capacity(n * 2);
        let mut phase = 0.0f64;
        for i in 0..n {
            let t = i as f64 / rate;
            let inst = tone_hz + fm_dev * (2.0 * PI * fm_hz * t).sin();
            phase += 2.0 * PI * inst / rate;
            let re = ((phase.cos() * 0.5 + 0.02) * 127.0).round().clamp(-128.0, 127.0) as i8;
            let im = ((phase.sin() * 0.5 - 0.03) * 127.0).round().clamp(-128.0, 127.0) as i8;
            out.push(re as u8);
            out.push(im as u8);
        }
        out
    }

    #[test]
    fn dsp_produces_audio_and_spectrum() {
        let rate = 2_000_000u32;
        let mut dsp = Dsp::new(rate);
        dsp.freq = 100_000_000;
        dsp.mode = "wfm".into();
        dsp.spectrum_min_interval = 0.0;
        let raw = synth_iq(rate as f64, chunk_samples_for(rate), 0.0, 75_000.0, 1_000.0);
        // Feed a few blocks so the fused audio filter history fills.
        let mut last = None;
        for _ in 0..4 {
            last = dsp.process(&raw, true, true);
        }
        let chunk = last.expect("chunk");
        assert!(!chunk.pcm.is_empty(), "audio should be produced");
        assert_eq!(chunk.pcm.len() % 2, 0);
        let spec = chunk.spectrum.expect("spectrum");
        assert_eq!(spec.len(), SPECTRUM_BINS);
        assert_eq!(chunk.spectrum_bins, SPECTRUM_BINS);
        assert_eq!(chunk.spectrum_span_hz, rate as f64);
        assert!(chunk.noise_db.map(|n| n.is_finite()).unwrap_or(false));
        assert_eq!(chunk.psd_db.as_ref().map(|p| p.len()), Some(SPECTRUM_BINS));
        assert_eq!(chunk.psd_span_hz, rate as f64);
        let raw_iq = chunk.raw_iq.expect("wideband iq");
        assert_eq!(raw_iq.len(), raw.len() / 2);
        // The block complex mean must have been removed.
        let mean: Complex32 = raw_iq.iter().copied().sum::<Complex32>() / raw_iq.len() as f32;
        assert!(mean.norm() < 1e-3, "mean = {mean}");
        let cu8 = chunk.iq_cu8.expect("cu8");
        assert_eq!(cu8.len(), raw.len());
        assert_eq!(cu8[0], raw[0] ^ 0x80);
        // The synthesised carrier sits at the centre after DC removal; the
        // interpolated centre bins should not be a huge outlier.
        let mid = SPECTRUM_BINS / 2;
        let nbr = (spec[mid - 4] as i32 + spec[mid + 4] as i32) / 2;
        assert!((spec[mid] as i32 - nbr).abs() < 32);
    }

    #[test]
    fn dsp_digital_mode_outputs_discriminator() {
        let rate = 2_000_000u32;
        let mut dsp = Dsp::new(rate);
        dsp.freq = 100_000_000;
        dsp.mode = "nfm".into();
        let raw = synth_iq(rate as f64, chunk_samples_for(rate), 0.0, 3_000.0, 800.0);
        let chunk = dsp.process(&raw, false, false).expect("chunk");
        assert!(!chunk.pcm.is_empty());
        assert!(chunk.iq_cu8.is_none());
        assert!(chunk.raw_iq.is_none());

        let mut dsp = Dsp::new(rate);
        dsp.freq = 100_000_000;
        dsp.mode = "p25".into();
        let chunk = dsp.process(&raw, false, false).expect("chunk");
        assert!(chunk.pcm.is_empty());
        assert_eq!(chunk.digital_mode.as_deref(), Some("p25"));
        let disc = chunk.digital_pcm.expect("digital pcm");
        assert!(!disc.is_empty());
        assert_eq!(disc.len() % 6, 0);
    }

    #[tokio::test]
    async fn ring_buffer_assembles_chunks_and_drops_oldest() {
        let dev = HackrfDevice::new("", 2_000_000);
        let need = chunk_bytes_for(2_000_000);
        // Simulate an opened device with a (never dereferenced) handle; the
        // DSP/USB layers are not touched by this ring-buffer test.
        dev.inner.opened.store(true, Ordering::SeqCst);
        dev.inner.lib_state.lock().unwrap().handle = Some(DevHandle(ptr::null_mut()));
        let a: Vec<u8> = (0..need / 2).map(|i| (i % 251) as u8).collect();
        let b: Vec<u8> = (0..need).map(|i| (i % 253) as u8).collect();
        let c: Vec<u8> = (0..need / 2).map(|i| (i % 241) as u8).collect();

        dev.inner.rx.push(&a);
        let waiter = {
            let inner = dev.inner.clone();
            tokio::spawn(async move { inner.take_raw_chunk().await })
        };
        tokio::task::yield_now().await;
        assert!(!waiter.is_finished());
        dev.inner.rx.push(&b);
        let got = waiter.await.unwrap().unwrap();
        assert_eq!(got.len(), need);
        assert_eq!(&got[..need / 2], &a[..]);
        assert_eq!(&got[need / 2..], &b[..need / 2]);

        // The unconsumed second half of `b` stays queued for the next block.
        dev.inner.rx.push(&c);
        let got = dev.inner.take_raw_chunk().await.unwrap();
        assert_eq!(got.len(), need);
        assert_eq!(&got[..need / 2], &b[need / 2..]);
        assert_eq!(&got[need / 2..], &c[..]);

        // Bounded queue: beyond RX_QUEUE_LIMIT the oldest bytes are dropped.
        let big = vec![7u8; RX_QUEUE_LIMIT + 1024];
        dev.inner.rx.push(&big);
        assert_eq!(dev.inner.rx.lock().buf.len(), RX_QUEUE_LIMIT);
        assert_eq!(dev.inner.rx.lock().buf.front().copied(), Some(7));
        let _ = dev.inner.rx.clear();
        assert_eq!(dev.inner.rx.lock().buf.len(), 0);

        // A callback failure surfaces to the reader instead of waiting.
        dev.inner.rx.set_fail("boom".into());
        assert_eq!(dev.inner.take_raw_chunk().await.unwrap_err(), "boom");
    }

    #[test]
    fn spectrum_pacing_honours_min_interval() {
        let rate = 2_000_000u32;
        let mut dsp = Dsp::new(rate);
        dsp.freq = 100_000_000;
        dsp.mode = "nfm".into();
        let raw = synth_iq(rate as f64, chunk_samples_for(rate), 0.0, 0.0, 0.0);
        let first = dsp.process(&raw, false, false).expect("chunk");
        assert!(first.spectrum.is_some());
        assert_eq!(dsp.spectrum_min_interval, SPECTRUM_MIN_INTERVAL);
        // The default gate is 56 ms; widen it so the wall-clock gate is
        // deterministic even on a slow debug build.
        dsp.spectrum_min_interval = 60.0;
        let second = dsp.process(&raw, false, false).expect("chunk");
        assert!(second.spectrum.is_none());
        assert!(second.noise_db.is_some(), "last noise estimate is carried over");
        assert!(second.psd_db.is_none());
        // Disabling the gate emits the next row immediately.
        dsp.spectrum_min_interval = 0.0;
        let third = dsp.process(&raw, false, false).expect("chunk");
        assert!(third.spectrum.is_some());

        // fps override math mirrors HackRF.set_spectrum_fps: 30 fps -> 1/30 - 6 ms.
        let value: f64 = 30.0;
        let gate = (1.0f64 / value - 0.006).max(0.010);
        assert!((gate - 0.027333333333333334).abs() < 1e-9);
        assert!((1.0f64 / 20.0 - 0.006 - 0.044).abs() < 1e-12);
        assert!((1.0f64 / 15.0 - 0.006 - 0.06066666666666667).abs() < 1e-12);
    }
}
