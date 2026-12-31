// SPDX-License-Identifier: GPL-3.0-or-later
//! RigExpert Fobos SDR backend through libusb (port of tuners/fobos.py).
//!
//! The Fobos SDR stream is a vendor-specific bulk endpoint on USB
//! ``16d0:132e``.  The wire protocol used here is the public "agile" protocol:
//! vendor control requests configure the receiver and start/stop streaming,
//! and endpoint ``0x81`` delivers packs of 4096 interleaved 14-bit I/Q
//! samples (uint16 words).  The received blocks are converted to complex64
//! and fed through the same pure-Rust DSP as the rtl_tcp backend.
//!
//! libusb-1.0 is loaded dynamically with `libloading`; on Windows the bundled
//! `libusb-1.0.dll` (vendor/windows-rtlsdr) is searched relative to the
//! executable, the working directory, SDRSCAN_HOME and the repo layout, and
//! `SDRSCAN_FOBOS_LIBUSB` can point at an explicit copy.
use super::base::{
    default_bandwidth, is_digital, now_ts, parse_option_i64, AudioChunk, GainProfile,
    SdrDevice, SPECTRUM_HI_DB, SPECTRUM_LO_DB,
};
use super::fastdecim::{split_fast_decim, FastStage};
use crate::analysis::percentile;
use crate::models::SdrInfo;
use async_trait::async_trait;
use num_complex::Complex32;
use serde::Serialize;
use serde_json::{json, Value};
use std::collections::{HashMap, VecDeque};
use std::ffi::{c_void, CStr};
use std::f64::consts::PI;
use std::os::raw::{c_char, c_int, c_long, c_uint};
use std::path::{Path, PathBuf};
use std::ptr::null_mut;
use std::sync::atomic::{AtomicBool, AtomicUsize, Ordering};
use std::sync::{Arc, Condvar, Mutex, OnceLock, Weak};
use std::time::{Duration, Instant};

// ---------------------------------------------------------------------------
// Protocol constants (kept in sync with tuners/fobos.py)
// ---------------------------------------------------------------------------
const FOBOS_VENDOR: u16 = 0x16D0;
const FOBOS_PRODUCT: u16 = 0x132E;
const FOBOS_BCD_AGILE: u16 = 0x0101;

const REQ_OUT: u8 = 0x40;
const REQ_IN: u8 = 0xC0;
const REQ_COMMAND: u8 = 0xE1;
const REQ_INFO: u8 = 0xE8;

const CMD_OPEN: u8 = 0x00;
const CMD_CLOSE: u8 = 0x01;
const CMD_START: u8 = 0x02;
const CMD_STOP: u8 = 0x03;
const CMD_SET_FREQUENCY: u8 = 0x10;
#[allow(dead_code)]
const CMD_SET_SAMPLE_RATE: u8 = 0x11;
#[allow(dead_code)]
const CMD_SET_BANDWIDTH: u8 = 0x12;
const CMD_SET_AUTO_BANDWIDTH: u8 = 0x13;
const CMD_SET_LNA: u8 = 0x22;
const CMD_SET_VGA: u8 = 0x23;
const FILTER_PRESETS: [u32; 19] = [
    500_000, 1_000_000, 1_500_000, 2_000_000, 2_400_000, 3_200_000,
    4_000_000, 5_000_000, 6_000_000, 7_000_000, 8_000_000, 10_000_000,
    12_500_000, 16_000_000, 20_000_000, 25_000_000, 32_000_000,
    40_000_000, 50_000_000,
];

const INFO_HW_REVISION: u16 = 0;
const INFO_FW_VERSION: u16 = 1;
const INFO_FW_BUILD: u16 = 2;

const EP_BULK_IN: u8 = 0x81;
const PACK_SAMPLES: usize = 4096;
const USB_WORD_MASK: u16 = 0x3FFF;
const USB_FLAG_IQ: u16 = 0x8000;
const USB_FLAG_ORDER: u16 = 0x4000;
const ADC_MIDSCALE: f64 = 8192.0;
const CONTROL_TIMEOUT_MS: u32 = 300;
const ASYNC_TRANSFER_COUNT: usize = 8;

// ---------------------------------------------------------------------------
// Hardware limits by major board revision (from pyfobos / libfobos-sdr-agile)
// ---------------------------------------------------------------------------
#[derive(Clone, Debug)]
struct Limits {
    min_freq: u64,
    max_freq: u64,
    min_rate: u32,
    max_rate: u32,
    rates: &'static [u32],
    lna_db: [f64; 4],
    vga_max_code: i32,
}

const LIMITS_RATES_23: &[u32] = &[
    8_000_000, 10_000_000, 12_500_000, 16_000_000, 20_000_000, 25_000_000, 32_000_000, 40_000_000,
    50_000_000,
];

/// Fobos streams above 20 MS/s hang the receiver on USB 2.x links.
const FOBOS_USB2_MAX_RATE: u32 = 20_000_000;

/// True when libusb reports a USB 2.x (or slower) link speed.
/// libusb speeds: 0 unknown, 1 low, 2 full, 3 high (USB 2), 4 super (USB 3),
/// 5 super+.  If unknown, a USB < 3.0 device descriptor is treated as USB 2.
fn usb_link_is_usb2(speed: i32, bcd_usb: u16) -> bool {
    matches!(speed, 1 | 2 | 3) || (speed <= 0 && bcd_usb < 0x0300)
}

fn limit_limits_for_usb_link(limits: &mut Limits, speed: i32, bcd_usb: u16) {
    if usb_link_is_usb2(speed, bcd_usb) {
        limits.max_rate = limits.max_rate.min(FOBOS_USB2_MAX_RATE);
    }
}

fn limits_for(major: i32) -> Limits {
    match major {
        2 => Limits {
            min_freq: 50_000_000,
            max_freq: 6_000_000_000,
            min_rate: 8_000_000,
            max_rate: 50_000_000,
            rates: LIMITS_RATES_23,
            lna_db: [0.0, 0.0, 16.0, 33.0],
            vga_max_code: 31,
        },
        4 => Limits {
            min_freq: 50_000_000,
            max_freq: 8_800_000_000,
            min_rate: 8_000_000,
            max_rate: 64_000_000,
            rates: &[],
            lna_db: [0.0, 0.0, 16.0, 33.0],
            vga_max_code: 31,
        },
        _ => Limits {
            min_freq: 50_000_000,
            max_freq: 6_000_000_000,
            min_rate: 8_000_000,
            max_rate: 50_000_000,
            rates: LIMITS_RATES_23,
            lna_db: [0.0, 0.0, 16.0, 33.0],
            vga_max_code: 31,
        },
    }
}

/// Nearest hardware-supported sample rate.
fn normalize_rate(limits: &Limits, hz: u32) -> u32 {
    let value = hz.clamp(limits.min_rate, limits.max_rate);
    if limits.rates.is_empty() {
        return value;
    }
    let mut best: Option<u32> = None;
    let mut best_diff = i64::MAX;
    for &r in limits.rates.iter() {
        if r > limits.max_rate || r < limits.min_rate {
            continue;
        }
        let d = (r as i64 - value as i64).abs();
        if d < best_diff {
            best = Some(r);
            best_diff = d;
        }
    }
    best.unwrap_or(value)
}

fn parse_hw_major(text: &str) -> i32 {
    let raw = text.trim().split('.').next().unwrap_or("");
    let digits: String = raw.chars().filter(|c| c.is_ascii_digit()).collect();
    digits.parse::<i32>().unwrap_or(3)
}

fn round1(v: f64) -> f64 {
    (v * 10.0).round_ties_even() / 10.0
}

/// Map the UI's 0..50 dB gain to (LNA code 0..3, VGA code 0..31).
fn gain_codes(limits: &Limits, db: Option<f64>) -> (i32, i32) {
    let Some(db) = db else {
        // No hardware AGC: use the top gain point (LNA +33 dB, VGA +16 dB).
        return (3, 8);
    };
    let target = db.clamp(0.0, 50.0);
    let (code, base) = if target >= 33.0 {
        (3, limits.lna_db[3])
    } else if target >= 16.0 {
        (2, limits.lna_db[2])
    } else {
        (0, limits.lna_db[0])
    };
    // Python's round() is half-to-even.
    let vga = ((target - base) / 2.0).round_ties_even() as i32;
    (code, vga.clamp(0, limits.vga_max_code))
}

/// Transfer geometry: units * 8192 samples per USB transfer (~13 ms at any rate).
fn rate_sizes(rate: u32) -> (usize, usize) {
    let units = ((rate as f64 / 614_400.0).round_ties_even() as i64).clamp(1, 128) as usize;
    let transfer_samples = units * 8192;
    (transfer_samples, transfer_samples * 4)
}

// ---------------------------------------------------------------------------
// libusb-1.0 dynamic binding
// ---------------------------------------------------------------------------
#[repr(C)]
#[derive(Clone, Copy, Default)]
struct UsbDeviceDescriptor {
    b_length: u8,
    b_descriptor_type: u8,
    bcd_usb: u16,
    b_device_class: u8,
    b_device_sub_class: u8,
    b_device_protocol: u8,
    b_max_packet_size0: u8,
    id_vendor: u16,
    id_product: u16,
    bcd_device: u16,
    i_manufacturer: u8,
    i_product: u8,
    i_serial_number: u8,
    b_num_configurations: u8,
}

#[repr(C)]
struct Timeval {
    tv_sec: c_long,
    tv_usec: c_long,
}

#[repr(C)]
struct UsbTransfer {
    dev_handle: *mut c_void,
    flags: u8,
    endpoint: u8,
    type_: u8,
    timeout: c_uint,
    status: c_int,
    length: c_int,
    actual_length: c_int,
    callback: Option<unsafe extern "system" fn(*mut UsbTransfer)>,
    user_data: *mut c_void,
    buffer: *mut u8,
    num_iso_packets: c_int,
}

type FnInit = unsafe extern "system" fn(*mut *mut c_void) -> c_int;
type FnExit = unsafe extern "system" fn(*mut c_void);
type FnGetDeviceList =
    unsafe extern "system" fn(*mut c_void, *mut *mut *mut c_void) -> isize;
type FnFreeDeviceList = unsafe extern "system" fn(*mut *mut c_void, c_int);
type FnGetDeviceDescriptor =
    unsafe extern "system" fn(*mut c_void, *mut UsbDeviceDescriptor) -> c_int;
type FnOpen = unsafe extern "system" fn(*mut c_void, *mut *mut c_void) -> c_int;
type FnClose = unsafe extern "system" fn(*mut c_void);
type FnClaimInterface = unsafe extern "system" fn(*mut c_void, c_int) -> c_int;
type FnReleaseInterface = unsafe extern "system" fn(*mut c_void, c_int) -> c_int;
type FnControlTransfer = unsafe extern "system" fn(
    *mut c_void,
    u8,
    u8,
    u16,
    u16,
    *mut u8,
    u16,
    c_uint,
) -> c_int;
#[allow(dead_code)]
type FnBulkTransfer = unsafe extern "system" fn(
    *mut c_void,
    u8,
    *mut u8,
    c_int,
    *mut c_int,
    c_uint,
) -> c_int;
type FnGetStringDescriptorAscii =
    unsafe extern "system" fn(*mut c_void, u8, *mut u8, c_int) -> c_int;
type FnErrorName = unsafe extern "system" fn(c_int) -> *const c_char;
type FnAllocTransfer = unsafe extern "system" fn(c_int) -> *mut UsbTransfer;
type FnFreeTransfer = unsafe extern "system" fn(*mut UsbTransfer);
type FnSubmitTransfer = unsafe extern "system" fn(*mut UsbTransfer) -> c_int;
type FnCancelTransfer = unsafe extern "system" fn(*mut UsbTransfer) -> c_int;
type FnHandleEventsTimeoutCompleted =
    unsafe extern "system" fn(*mut c_void, *const Timeval, *mut c_int) -> c_int;
type FnWrapSysDevice = unsafe extern "system" fn(*mut c_void, isize, *mut *mut c_void) -> c_int;
type FnGetDevice = unsafe extern "system" fn(*mut c_void) -> *mut c_void;
type FnResetDevice = unsafe extern "system" fn(*mut c_void) -> c_int;
type FnClearHalt = unsafe extern "system" fn(*mut c_void, u8) -> c_int;
type FnGetDeviceSpeed = unsafe extern "system" fn(*mut c_void) -> c_int;

struct LibUsb {
    _lib: libloading::Library,
    path: String,
    init: FnInit,
    exit: FnExit,
    get_device_list: FnGetDeviceList,
    free_device_list: FnFreeDeviceList,
    get_device_descriptor: FnGetDeviceDescriptor,
    open: FnOpen,
    close: FnClose,
    claim_interface: FnClaimInterface,
    release_interface: FnReleaseInterface,
    control_transfer: FnControlTransfer,
    #[allow(dead_code)]
    bulk_transfer: FnBulkTransfer,
    get_string_descriptor_ascii: FnGetStringDescriptorAscii,
    error_name: FnErrorName,
    alloc_transfer: FnAllocTransfer,
    free_transfer: FnFreeTransfer,
    submit_transfer: FnSubmitTransfer,
    cancel_transfer: FnCancelTransfer,
    handle_events_timeout_completed: FnHandleEventsTimeoutCompleted,
    wrap_sys_device: Option<FnWrapSysDevice>,
    get_device: Option<FnGetDevice>,
    #[allow(dead_code)]
    reset_device: Option<FnResetDevice>,
    #[allow(dead_code)]
    clear_halt: Option<FnClearHalt>,
    get_device_speed: Option<FnGetDeviceSpeed>,
}

impl LibUsb {
    fn from_library(lib: libloading::Library, path: &str) -> Result<Self, String> {
        macro_rules! req {
            ($name:literal, $ty:ty) => {{
                let sym = unsafe { lib.get::<$ty>(concat!($name, "\0").as_bytes()) }
                    .map_err(|e| format!("{}: {e}", $name))?;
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
        let init: FnInit = req!("libusb_init", FnInit);
        let exit: FnExit = req!("libusb_exit", FnExit);
        let get_device_list: FnGetDeviceList = req!("libusb_get_device_list", FnGetDeviceList);
        let free_device_list: FnFreeDeviceList = req!("libusb_free_device_list", FnFreeDeviceList);
        let get_device_descriptor: FnGetDeviceDescriptor =
            req!("libusb_get_device_descriptor", FnGetDeviceDescriptor);
        let open: FnOpen = req!("libusb_open", FnOpen);
        let close: FnClose = req!("libusb_close", FnClose);
        let claim_interface: FnClaimInterface =
            req!("libusb_claim_interface", FnClaimInterface);
        let release_interface: FnReleaseInterface =
            req!("libusb_release_interface", FnReleaseInterface);
        let control_transfer: FnControlTransfer =
            req!("libusb_control_transfer", FnControlTransfer);
        let bulk_transfer: FnBulkTransfer = req!("libusb_bulk_transfer", FnBulkTransfer);
        let get_string_descriptor_ascii: FnGetStringDescriptorAscii =
            req!("libusb_get_string_descriptor_ascii", FnGetStringDescriptorAscii);
        let error_name: FnErrorName = req!("libusb_error_name", FnErrorName);
        let alloc_transfer: FnAllocTransfer = req!("libusb_alloc_transfer", FnAllocTransfer);
        let free_transfer: FnFreeTransfer = req!("libusb_free_transfer", FnFreeTransfer);
        let submit_transfer: FnSubmitTransfer = req!("libusb_submit_transfer", FnSubmitTransfer);
        let cancel_transfer: FnCancelTransfer = req!("libusb_cancel_transfer", FnCancelTransfer);
        let handle_events_timeout_completed: FnHandleEventsTimeoutCompleted =
            req!("libusb_handle_events_timeout_completed", FnHandleEventsTimeoutCompleted);
        let wrap_sys_device: Option<FnWrapSysDevice> =
            opt!("libusb_wrap_sys_device", FnWrapSysDevice);
        let get_device: Option<FnGetDevice> = opt!("libusb_get_device", FnGetDevice);
        let reset_device: Option<FnResetDevice> = opt!("libusb_reset_device", FnResetDevice);
        let clear_halt: Option<FnClearHalt> = opt!("libusb_clear_halt", FnClearHalt);
        let get_device_speed: Option<FnGetDeviceSpeed> =
            opt!("libusb_get_device_speed", FnGetDeviceSpeed);
        Ok(Self {
            _lib: lib,
            path: path.to_string(),
            init,
            exit,
            get_device_list,
            free_device_list,
            get_device_descriptor,
            open,
            close,
            claim_interface,
            release_interface,
            control_transfer,
            bulk_transfer,
            get_string_descriptor_ascii,
            error_name,
            alloc_transfer,
            free_transfer,
            submit_transfer,
            cancel_transfer,
            handle_events_timeout_completed,
            wrap_sys_device,
            get_device,
            reset_device,
            clear_halt,
            get_device_speed,
        })
    }

    fn error_text(&self, rc: c_int) -> String {
        let p = unsafe { (self.error_name)(rc) };
        if !p.is_null() {
            if let Ok(s) = unsafe { CStr::from_ptr(p) }.to_str() {
                if !s.is_empty() {
                    return format!("{s} ({rc})");
                }
            }
        }
        format!("libusb error {rc}")
    }
}

fn libusb_candidates() -> Vec<String> {
    let mut out: Vec<String> = Vec::new();
    let push = |out: &mut Vec<String>, s: String| {
        if !s.is_empty() && !out.iter().any(|x| x.eq_ignore_ascii_case(&s)) {
            out.push(s);
        }
    };
    if let Ok(value) = std::env::var("SDRSCAN_FOBOS_LIBUSB") {
        let t = value.trim();
        if !t.is_empty() {
            push(&mut out, t.to_string());
        }
    }
    #[cfg(windows)]
    {
        let name = "libusb-1.0.dll";
        let mut roots: Vec<PathBuf> = Vec::new();
        if let Ok(exe) = std::env::current_exe() {
            if let Some(dir) = exe.parent() {
                roots.push(dir.to_path_buf());
                let mut anc = dir.parent();
                for _ in 0..5 {
                    match anc {
                        Some(a) => {
                            roots.push(a.to_path_buf());
                            anc = a.parent();
                        }
                        None => break,
                    }
                }
            }
        }
        if let Ok(cwd) = std::env::current_dir() {
            roots.push(cwd);
        }
        if let Ok(home) = std::env::var("SDRSCAN_HOME") {
            if !home.trim().is_empty() {
                roots.push(PathBuf::from(home.trim()));
            }
        }
        let manifest = Path::new(env!("CARGO_MANIFEST_DIR"));
        roots.push(manifest.to_path_buf());
        if let Some(parent) = manifest.parent() {
            roots.push(parent.to_path_buf());
        }
        let subs = [
            "",
            "vendor/windows-rtlsdr",
            "windows-rtlsdr",
            "windows-rtlsdr/vendor",
            "windows",
            "server/windows",
            "vendor/windows-hackrf",
            "vendor",
        ];
        for root in &roots {
            for sub in subs {
                let p = if sub.is_empty() {
                    root.join(name)
                } else {
                    root.join(sub).join(name)
                };
                if p.is_file() {
                    push(&mut out, p.to_string_lossy().into_owned());
                }
            }
        }
        // Repo layout relative to the manifest dir (rust-server -> repo root).
        if let Some(parent) = manifest.parent() {
            for rel in [
                "vendor/windows-rtlsdr",
                "server/windows",
                "vendor/windows-hackrf",
                "rust-server/vendor/windows-rtlsdr",
            ] {
                let p = parent.join(rel).join(name);
                if p.is_file() {
                    push(&mut out, p.to_string_lossy().into_owned());
                }
            }
        }
        push(&mut out, name.to_string());
    }
    #[cfg(not(windows))]
    {
        #[cfg(target_os = "linux")]
        for root in [
            "libusb-1.0.so.0",
            "/usr/lib/x86_64-linux-gnu/libusb-1.0.so.0",
            "/usr/lib/aarch64-linux-gnu/libusb-1.0.so.0",
            "/usr/lib/libusb-1.0.so.0",
            "/usr/local/lib/libusb-1.0.so.0",
            "libfobosusb.so",
        ] {
            push(&mut out, root.to_string());
        }
        #[cfg(not(target_os = "linux"))]
        for root in ["libusb-1.0.so.0", "libusb-1.0.dylib", "libfobosusb.so"] {
            push(&mut out, root.to_string());
        }
    }
    out
}

fn try_load_candidate(cand: &str) -> Result<LibUsb, String> {
    let p = Path::new(cand);
    let lib = if p.is_file() {
        #[cfg(windows)]
        {
            use libloading::os::windows::{
                Library as WinLibrary, LOAD_LIBRARY_SEARCH_DEFAULT_DIRS,
                LOAD_LIBRARY_SEARCH_DLL_LOAD_DIR,
            };
            let abs = if p.is_absolute() {
                p.to_path_buf()
            } else {
                std::env::current_dir()
                    .map(|d| d.join(p))
                    .unwrap_or_else(|_| p.to_path_buf())
            };
            match unsafe {
                WinLibrary::load_with_flags(
                    &abs,
                    LOAD_LIBRARY_SEARCH_DLL_LOAD_DIR | LOAD_LIBRARY_SEARCH_DEFAULT_DIRS,
                )
            } {
                Ok(l) => l.into(),
                Err(_) => unsafe { libloading::Library::new(&abs).map_err(|e| e.to_string())? },
            }
        }
        #[cfg(not(windows))]
        {
            unsafe { libloading::Library::new(p).map_err(|e| e.to_string())? }
        }
    } else if !p.is_absolute() && !cand.contains('/') && !cand.contains('\\') {
        unsafe { libloading::Library::new(cand).map_err(|e| e.to_string())? }
    } else {
        return Err("file not found".into());
    };
    LibUsb::from_library(lib, cand)
}

fn load_libusb() -> Result<Arc<LibUsb>, String> {
    static CACHE: OnceLock<Result<Arc<LibUsb>, String>> = OnceLock::new();
    CACHE
        .get_or_init(|| {
            let mut errors: Vec<String> = Vec::new();
            for cand in libusb_candidates() {
                match try_load_candidate(&cand) {
                    Ok(lib) => {
                        eprintln!("[fobos] using libusb: {}", lib.path);
                        return Ok(Arc::new(lib));
                    }
                    Err(e) => errors.push(format!("{cand}: {e}")),
                }
            }
            Err(format!(
                "libusb-1.0 not found (libusb-1.0.dll / libusb-1.0.so.0); \
                 set SDRSCAN_FOBOS_LIBUSB [{errors_joined}]",
                errors_joined = errors.join(" | ")
            ))
        })
        .clone()
}

fn read_string(lib: &LibUsb, handle: *mut c_void, index: u8) -> String {
    if index == 0 || handle.is_null() {
        return String::new();
    }
    let mut buf = [0u8; 128];
    let rc = unsafe {
        (lib.get_string_descriptor_ascii)(handle, index, buf.as_mut_ptr(), 127)
    };
    if rc > 0 {
        let n = (rc as usize).min(buf.len());
        cstr_prefix(&buf[..n])
    } else {
        String::new()
    }
}

fn cstr_prefix(bytes: &[u8]) -> String {
    let end = bytes.iter().position(|&b| b == 0).unwrap_or(bytes.len());
    String::from_utf8_lossy(&bytes[..end]).trim().to_string()
}

// ---------------------------------------------------------------------------
// Discovery
// ---------------------------------------------------------------------------
/// Information about one connected Fobos SDR (mirrors `list_fobos_devices()`).
#[derive(Clone, Debug, Serialize)]
pub struct FobosDeviceInfo {
    pub index: usize,
    pub bcd: u16,
    pub serial: String,
    pub manufacturer: String,
    pub product: String,
    pub agile: bool,
}

fn try_list_devices() -> Result<Vec<FobosDeviceInfo>, String> {
    let lib = load_libusb()?;
    let mut ctx: *mut c_void = null_mut();
    let rc = unsafe { (lib.init)(&mut ctx) };
    if rc != 0 || ctx.is_null() {
        return Err(format!("libusb_init failed: {}", lib.error_text(rc)));
    }
    let out = (|| -> Vec<FobosDeviceInfo> {
        let mut out: Vec<FobosDeviceInfo> = Vec::new();
        let mut list: *mut *mut c_void = null_mut();
        let count = unsafe { (lib.get_device_list)(ctx, &mut list) };
        if count <= 0 || list.is_null() {
            return out;
        }
        let devices = unsafe { std::slice::from_raw_parts(list, count as usize) };
        for &dev in devices {
            let mut desc = UsbDeviceDescriptor::default();
            if unsafe { (lib.get_device_descriptor)(dev, &mut desc) } != 0 {
                continue;
            }
            if desc.id_vendor != FOBOS_VENDOR || desc.id_product != FOBOS_PRODUCT {
                continue;
            }
            let mut item = FobosDeviceInfo {
                index: out.len(),
                bcd: desc.bcd_device,
                serial: String::new(),
                manufacturer: String::new(),
                product: "Fobos SDR".into(),
                agile: desc.bcd_device == FOBOS_BCD_AGILE,
            };
            let mut h: *mut c_void = null_mut();
            if unsafe { (lib.open)(dev, &mut h) } == 0 && !h.is_null() {
                item.serial = read_string(&lib, h, desc.i_serial_number);
                item.manufacturer = read_string(&lib, h, desc.i_manufacturer);
                let product = read_string(&lib, h, desc.i_product);
                if !product.is_empty() {
                    item.product = product;
                }
                unsafe { (lib.close)(h) };
            }
            out.push(item);
        }
        unsafe { (lib.free_device_list)(list, 1) };
        out
    })();
    unsafe { (lib.exit)(ctx) };
    Ok(out)
}

/// Connected Fobos SDR receivers (empty if libusb/device is unavailable).
pub fn list_devices() -> Vec<FobosDeviceInfo> {
    match try_list_devices() {
        Ok(v) => v,
        Err(e) => {
            eprintln!("[fobos] enumeration unavailable: {e}");
            Vec::new()
        }
    }
}

// ---------------------------------------------------------------------------
// Asynchronous USB bulk stream (libusb async transfers + callback)
// ---------------------------------------------------------------------------
struct StreamState {
    /// `*mut UsbTransfer` values stored as usize (owned by this state).
    transfers: Vec<usize>,
    buffers: Vec<Box<[u8]>>,
    inflight: Vec<bool>,
    ready: VecDeque<(usize, usize)>,
    ready_bytes: usize,
    active: usize,
    abort: bool,
    stop: bool,
    fail: Option<String>,
}

struct StreamShared {
    lib: Arc<LibUsb>,
    ctx: usize,
    state: Mutex<StreamState>,
    cv: Condvar,
}

fn registry() -> &'static Mutex<HashMap<usize, (Weak<StreamShared>, usize)>> {
    static REGISTRY: OnceLock<Mutex<HashMap<usize, (Weak<StreamShared>, usize)>>> =
        OnceLock::new();
    REGISTRY.get_or_init(|| Mutex::new(HashMap::new()))
}

unsafe extern "system" fn transfer_cb(t: *mut UsbTransfer) {
    if t.is_null() {
        return;
    }
    let (status, actual) = {
        let tr = &*t;
        (tr.status, tr.actual_length)
    };
    let key = t as usize;
    let entry = {
        let reg = registry().lock().unwrap_or_else(|e| e.into_inner());
        reg.get(&key).map(|(w, i)| (w.clone(), *i))
    };
    let Some((weak, idx)) = entry else {
        return;
    };
    let Some(shared) = weak.upgrade() else {
        return;
    };
    let mut st = shared.state.lock().unwrap_or_else(|e| e.into_inner());
    if let Some(flag) = st.inflight.get_mut(idx) {
        if *flag {
            *flag = false;
            st.active = st.active.saturating_sub(1);
        }
    }
    if st.abort || st.stop {
        shared.cv.notify_all();
        return;
    }
    if status == 0 {
        let len = actual.max(0) as usize;
        st.ready.push_back((idx, len));
        st.ready_bytes += len;
        shared.cv.notify_all();
    } else if status != 3 {
        // LIBUSB_TRANSFER_CANCELLED (3) is expected on stop.
        let text = match status {
            1 => "error".to_string(),
            2 => "timed out".to_string(),
            4 => "stall".to_string(),
            5 => "no device".to_string(),
            6 => "overflow".to_string(),
            other => format!("transfer status {other}"),
        };
        st.fail = Some(format!("Fobos stream failed: {text}"));
        st.abort = true;
        shared.cv.notify_all();
    }
}

fn reader_loop(shared: Arc<StreamShared>) {
    let tv = Timeval {
        tv_sec: 0,
        tv_usec: 10_000,
    };
    loop {
        let (active, abort, stop) = {
            let st = shared.state.lock().unwrap_or_else(|e| e.into_inner());
            (st.active, st.abort, st.stop)
        };
        if active == 0 && (abort || stop) {
            break;
        }
        unsafe {
            (shared.lib.handle_events_timeout_completed)(
                shared.ctx as *mut c_void,
                &tv,
                null_mut(),
            );
        }
    }
}

fn take_chunk_items(
    shared: &Arc<StreamShared>,
    need: usize,
) -> Result<Vec<(usize, usize)>, String> {
    let mut st = shared.state.lock().unwrap_or_else(|e| e.into_inner());
    loop {
        if let Some(f) = &st.fail {
            return Err(f.clone());
        }
        if st.stop {
            return Err("Fobos device is not open".into());
        }
        if st.ready_bytes >= need && !st.ready.is_empty() {
            let mut items: Vec<(usize, usize)> = Vec::new();
            let mut got = 0usize;
            while got < need {
                match st.ready.pop_front() {
                    Some((idx, len)) => {
                        items.push((idx, len));
                        got += len;
                    }
                    None => break,
                }
            }
            st.ready_bytes = st.ready_bytes.saturating_sub(got);
            if items.is_empty() {
                continue;
            }
            return Ok(items);
        }
        let (guard, timeout) = shared
            .cv
            .wait_timeout(st, Duration::from_secs(1))
            .unwrap_or_else(|e| e.into_inner());
        st = guard;
        if timeout.timed_out() {
            if let Some(f) = &st.fail {
                return Err(f.clone());
            }
            if st.stop {
                return Err("Fobos device is not open".into());
            }
            return Err("Fobos stream timeout".into());
        }
    }
}

/// Return consumed transfers to libusb so the stream keeps flowing.
fn release_items(shared: &Arc<StreamShared>, items: &[(usize, usize)]) {
    let mut notify = false;
    {
        let mut st = shared.state.lock().unwrap_or_else(|e| e.into_inner());
        if st.stop || st.abort {
            return;
        }
        for &(idx, _len) in items {
            if idx >= st.transfers.len() {
                continue;
            }
            if idx < st.inflight.len() && st.inflight[idx] {
                continue;
            }
            let tptr = st.transfers[idx] as *mut UsbTransfer;
            let rc = unsafe { (shared.lib.submit_transfer)(tptr) };
            if rc != 0 {
                let msg = format!("Fobos resubmit failed: {}", shared.lib.error_text(rc));
                if st.fail.is_none() {
                    st.fail = Some(msg);
                }
                st.abort = true;
                notify = true;
                break;
            }
            if idx < st.inflight.len() {
                st.inflight[idx] = true;
            }
            st.active += 1;
        }
    }
    if notify {
        shared.cv.notify_all();
    }
}

fn signal_stop(shared: &StreamShared) {
    let mut st = shared.state.lock().unwrap_or_else(|e| e.into_inner());
    st.stop = true;
    st.abort = true;
    shared.cv.notify_all();
}

fn free_transfers(shared: &StreamShared) {
    let transfers: Vec<usize> = {
        let mut st = shared.state.lock().unwrap_or_else(|e| e.into_inner());
        let transfers = std::mem::take(&mut st.transfers);
        {
            let mut reg = registry().lock().unwrap_or_else(|e| e.into_inner());
            for t in &transfers {
                reg.remove(t);
            }
        }
        st.buffers.clear();
        st.inflight.clear();
        st.ready.clear();
        st.ready_bytes = 0;
        transfers
    };
    for t in transfers {
        unsafe { (shared.lib.free_transfer)(t as *mut UsbTransfer) };
    }
}

/// Open handle + libusb context for one connected Fobos SDR.
struct UsbStream {
    lib: Arc<LibUsb>,
    ctx: usize,
    handle: usize,
    ctrl_lock: Mutex<()>,
    reader: Mutex<Option<Reader>>,
}

struct Reader {
    shared: Arc<StreamShared>,
    thread: std::thread::JoinHandle<()>,
}

impl UsbStream {
    fn send_cmd_raw(&self, cmd: u8, arg: u16) -> c_int {
        let _g = self.ctrl_lock.lock().unwrap_or_else(|e| e.into_inner());
        unsafe {
            (self.lib.control_transfer)(
                self.handle as *mut c_void,
                REQ_OUT,
                REQ_COMMAND,
                cmd as u16,
                arg,
                null_mut(),
                0,
                CONTROL_TIMEOUT_MS,
            )
        }
    }

    fn send_cmd(&self, cmd: u8, arg: u16) -> Result<(), String> {
        let rc = self.send_cmd_raw(cmd, arg);
        if rc < 0 {
            Err(format!(
                "Fobos command 0x{cmd:02x}: {}",
                self.lib.error_text(rc)
            ))
        } else {
            Ok(())
        }
    }

    fn send_cmd_ignore(&self, cmd: u8, arg: u16) -> c_int {
        self.send_cmd_raw(cmd, arg)
    }

    fn send_u64(&self, cmd: u8, value: u64) -> Result<(), String> {
        let payload = value.to_le_bytes();
        let rc = {
            let _g = self.ctrl_lock.lock().unwrap_or_else(|e| e.into_inner());
            unsafe {
                (self.lib.control_transfer)(
                    self.handle as *mut c_void,
                    REQ_OUT,
                    REQ_COMMAND,
                    cmd as u16,
                    0,
                    payload.as_ptr() as *mut u8,
                    8,
                    CONTROL_TIMEOUT_MS,
                )
            }
        };
        if rc < 0 {
            Err(format!(
                "Fobos command 0x{cmd:02x}: {}",
                self.lib.error_text(rc)
            ))
        } else if rc != 8 {
            Err(format!(
                "Fobos command 0x{cmd:02x}: short control transfer ({rc}/8)"
            ))
        } else {
            Ok(())
        }
    }

    fn read_info(&self, which: u16) -> String {
        let mut buf = [0u8; 64];
        let rc = {
            let _g = self.ctrl_lock.lock().unwrap_or_else(|e| e.into_inner());
            unsafe {
                (self.lib.control_transfer)(
                    self.handle as *mut c_void,
                    REQ_IN,
                    REQ_INFO,
                    which,
                    0,
                    buf.as_mut_ptr(),
                    63,
                    CONTROL_TIMEOUT_MS,
                )
            }
        };
        if rc <= 0 {
            return String::new();
        }
        let n = (rc as usize).min(buf.len());
        cstr_prefix(&buf[..n])
    }
}

/// Allocate the transfer pool, configure and start the receiver, launch the
/// event thread and submit the first batch of bulk reads.
fn start_reader(inner: &FobosInner, stream: &Arc<UsbStream>) -> Result<(), String> {
    let lib = stream.lib.clone();
    let transfer_samples = inner.transfer_samples.load(Ordering::SeqCst);
    let transfer_bytes = transfer_samples * 4;
    let count = ASYNC_TRANSFER_COUNT;
    let shared = Arc::new(StreamShared {
        lib: lib.clone(),
        ctx: stream.ctx,
        state: Mutex::new(StreamState {
            transfers: Vec::new(),
            buffers: Vec::new(),
            inflight: vec![false; count],
            ready: VecDeque::new(),
            ready_bytes: 0,
            active: 0,
            abort: false,
            stop: false,
            fail: None,
        }),
        cv: Condvar::new(),
    });

    let mut transfers: Vec<usize> = Vec::with_capacity(count);
    let mut buffers: Vec<Box<[u8]>> = Vec::with_capacity(count);
    let mut failed: Option<String> = None;
    for i in 0..count {
        let mut buf = vec![0u8; transfer_bytes].into_boxed_slice();
        let tptr = unsafe { (lib.alloc_transfer)(0) };
        if tptr.is_null() {
            failed = Some("libusb_alloc_transfer failed".into());
            buffers.push(buf);
            break;
        }
        let bptr = buf.as_mut_ptr();
        unsafe {
            let t = &mut *tptr;
            t.dev_handle = stream.handle as *mut c_void;
            t.flags = 0;
            t.endpoint = EP_BULK_IN;
            t.type_ = 2; // LIBUSB_TRANSFER_TYPE_BULK
            t.timeout = 0;
            t.status = 0;
            t.length = transfer_bytes as c_int;
            t.actual_length = 0;
            t.callback = Some(transfer_cb);
            t.user_data = (i + 1) as *mut c_void;
            t.buffer = bptr;
            t.num_iso_packets = 0;
        }
        buffers.push(buf);
        transfers.push(tptr as usize);
    }
    if let Some(e) = failed {
        for t in &transfers {
            unsafe { (lib.free_transfer)(*t as *mut UsbTransfer) };
        }
        return Err(e);
    }
    {
        let mut reg = registry().lock().unwrap_or_else(|e| e.into_inner());
        for (i, t) in transfers.iter().enumerate() {
            reg.insert(*t, (Arc::downgrade(&shared), i));
        }
    }
    {
        let mut st = shared.state.lock().unwrap_or_else(|e| e.into_inner());
        st.transfers = transfers.clone();
        st.buffers = buffers;
    }

    // CMD_START takes the number of 4096-sample packs.
    if let Err(e) = stream.send_cmd(CMD_START, (transfer_samples / PACK_SAMPLES) as u16) {
        free_transfers(&shared);
        return Err(e);
    }

    let mut submit_err: Option<String> = None;
    {
        let mut st = shared.state.lock().unwrap_or_else(|e| e.into_inner());
        for (i, t) in transfers.iter().enumerate() {
            let rc = unsafe { (lib.submit_transfer)(*t as *mut UsbTransfer) };
            if rc != 0 {
                submit_err = Some(lib.error_text(rc));
                st.abort = true;
                break;
            }
            st.inflight[i] = true;
            st.active += 1;
        }
    }
    if let Some(err) = submit_err {
        // Cancel the accepted transfers, pump events until they are done.
        let to_cancel: Vec<usize> = {
            let mut st = shared.state.lock().unwrap_or_else(|e| e.into_inner());
            st.abort = true;
            st.stop = true;
            shared.cv.notify_all();
            st.transfers
                .iter()
                .enumerate()
                .filter(|(i, _)| st.inflight.get(*i).copied().unwrap_or(false))
                .map(|(_, t)| *t)
                .collect()
        };
        for t in to_cancel {
            unsafe { (lib.cancel_transfer)(t as *mut UsbTransfer) };
        }
        let tv = Timeval {
            tv_sec: 0,
            tv_usec: 10_000,
        };
        for _ in 0..100 {
            let active = {
                let st = shared.state.lock().unwrap_or_else(|e| e.into_inner());
                st.active
            };
            if active == 0 {
                break;
            }
            unsafe {
                (lib.handle_events_timeout_completed)(
                    stream.ctx as *mut c_void,
                    &tv,
                    null_mut(),
                );
            }
        }
        free_transfers(&shared);
        return Err(format!("Fobos submit failed: {err}"));
    }

    let loop_shared = shared.clone();
    let thread = std::thread::Builder::new()
        .name("fobos-usb".into())
        .spawn(move || reader_loop(loop_shared));
    let thread = match thread {
        Ok(t) => t,
        Err(e) => {
            signal_stop(&shared);
            // Pump until in-flight transfers are cancelled.
            let tv = Timeval {
                tv_sec: 0,
                tv_usec: 10_000,
            };
            for _ in 0..100 {
                let active = {
                    let st = shared.state.lock().unwrap_or_else(|e| e.into_inner());
                    st.active
                };
                if active == 0 {
                    break;
                }
                unsafe {
                    (lib.handle_events_timeout_completed)(
                        stream.ctx as *mut c_void,
                        &tv,
                        null_mut(),
                    );
                }
            }
            free_transfers(&shared);
            return Err(format!("Fobos reader thread failed: {e}"));
        }
    };
    stream
        .reader
        .lock()
        .unwrap_or_else(|e| e.into_inner())
        .replace(Reader { shared, thread });
    Ok(())
}

/// Cancel in-flight transfers, wait for the event thread and free the pool.
fn stop_reader(stream: &Arc<UsbStream>) {
    let reader = stream
        .reader
        .lock()
        .unwrap_or_else(|e| e.into_inner())
        .take();
    let Some(reader) = reader else {
        return;
    };
    let Reader { shared, thread } = reader;
    let to_cancel: Vec<usize> = {
        let mut st = shared.state.lock().unwrap_or_else(|e| e.into_inner());
        st.stop = true;
        st.abort = true;
        shared.cv.notify_all();
        st.transfers
            .iter()
            .enumerate()
            .filter(|(i, _)| st.inflight.get(*i).copied().unwrap_or(false))
            .map(|(_, t)| *t)
            .collect()
    };
    for t in to_cancel {
        unsafe { (shared.lib.cancel_transfer)(t as *mut UsbTransfer) };
    }
    let _ = thread.join();
    free_transfers(&shared);
}

// ---------------------------------------------------------------------------
// Raw Fobos pack conversion
// ---------------------------------------------------------------------------
/// Decode `n_pairs` interleaved 14-bit I/Q words into normalised complex
/// samples (centred on the block means, scaled by 1/8192).
#[inline]
fn convert_raw_span(
    raw: &[u8],
    n_pairs: usize,
    i_word: usize,
    mi: f32,
    mq: f32,
    scale: f32,
    dst: &mut [Complex32],
) {
    #[cfg(target_arch = "x86_64")]
    {
        if n_pairs >= 8 && std::arch::is_x86_feature_detected!("avx2") {
            // SAFETY: feature detection just confirmed AVX2.
            unsafe { convert_raw_span_avx2(raw, n_pairs, i_word, mi, mq, scale, dst) };
            return;
        }
    }
    convert_raw_span_scalar(raw, n_pairs, i_word, mi, mq, scale, dst);
}

fn convert_raw_span_scalar(
    raw: &[u8],
    n_pairs: usize,
    i_word: usize,
    mi: f32,
    mq: f32,
    scale: f32,
    dst: &mut [Complex32],
) {
    let bytes = &raw[..n_pairs * 4];
    if i_word == 0 {
        for (chunk, d) in bytes.chunks_exact(4).zip(dst.iter_mut()) {
            let a = u16::from_le_bytes([chunk[0], chunk[1]]) & USB_WORD_MASK;
            let b = u16::from_le_bytes([chunk[2], chunk[3]]) & USB_WORD_MASK;
            d.re = (a as f32 - mi) * scale;
            d.im = (b as f32 - mq) * scale;
        }
    } else {
        for (chunk, d) in bytes.chunks_exact(4).zip(dst.iter_mut()) {
            let a = u16::from_le_bytes([chunk[0], chunk[1]]) & USB_WORD_MASK;
            let b = u16::from_le_bytes([chunk[2], chunk[3]]) & USB_WORD_MASK;
            d.re = (b as f32 - mi) * scale;
            d.im = (a as f32 - mq) * scale;
        }
    }
}

#[cfg(target_arch = "x86_64")]
#[target_feature(enable = "avx2")]
unsafe fn convert_raw_span_avx2(
    raw: &[u8],
    n_pairs: usize,
    i_word: usize,
    mi: f32,
    mq: f32,
    scale: f32,
    dst: &mut [Complex32],
) {
    use std::arch::x86_64::*;
    let src = raw.as_ptr();
    let out = dst.as_mut_ptr() as *mut f32;
    let mask = _mm256_set1_epi16(USB_WORD_MASK as i16);
    // Per-128-bit-lane byte shuffle that swaps the two u16 words of each pair.
    let swap = _mm256_setr_epi8(
        2, 3, 0, 1, 6, 7, 4, 5, 10, 11, 8, 9, 14, 15, 12, 13, 2, 3, 0, 1, 6, 7, 4, 5, 10, 11, 8,
        9, 14, 15, 12, 13,
    );
    // Pack even (I) / odd (Q) u16 words from a 128-bit lane into 8 bytes.
    let sel_i = _mm_setr_epi8(0, 1, 4, 5, 8, 9, 12, 13, -1, -1, -1, -1, -1, -1, -1, -1);
    let sel_q = _mm_setr_epi8(2, 3, 6, 7, 10, 11, 14, 15, -1, -1, -1, -1, -1, -1, -1, -1);
    let vmi = _mm256_set1_ps(mi);
    let vmq = _mm256_set1_ps(mq);
    let vscale = _mm256_set1_ps(scale);
    let mut k = 0usize;
    while k + 8 <= n_pairs {
        let mut v = _mm256_loadu_si256(src.add(k * 4) as *const __m256i);
        v = _mm256_and_si256(v, mask);
        if i_word != 0 {
            v = _mm256_shuffle_epi8(v, swap);
        }
        let lo = _mm256_castsi256_si128(v);
        let hi = _mm256_extracti128_si256(v, 1);
        let i16v = _mm_unpacklo_epi64(_mm_shuffle_epi8(lo, sel_i), _mm_shuffle_epi8(hi, sel_i));
        let q16v = _mm_unpacklo_epi64(_mm_shuffle_epi8(lo, sel_q), _mm_shuffle_epi8(hi, sel_q));
        let ri = _mm256_cvtepi32_ps(_mm256_cvtepu16_epi32(i16v));
        let rq = _mm256_cvtepi32_ps(_mm256_cvtepu16_epi32(q16v));
        let ri = _mm256_mul_ps(_mm256_sub_ps(ri, vmi), vscale);
        let rq = _mm256_mul_ps(_mm256_sub_ps(rq, vmq), vscale);
        let ulo = _mm256_unpacklo_ps(ri, rq);
        let uhi = _mm256_unpackhi_ps(ri, rq);
        let o0 = _mm256_permute2f128_ps(ulo, uhi, 0x20);
        let o1 = _mm256_permute2f128_ps(ulo, uhi, 0x31);
        _mm256_storeu_ps(out.add(k * 2), o0);
        _mm256_storeu_ps(out.add(k * 2 + 8), o1);
        k += 8;
    }
    while k < n_pairs {
        let off = k * 4;
        let a = u16::from_le_bytes([*src.add(off), *src.add(off + 1)]) & USB_WORD_MASK;
        let b = u16::from_le_bytes([*src.add(off + 2), *src.add(off + 3)]) & USB_WORD_MASK;
        let (ci, cq) = if i_word == 0 { (a, b) } else { (b, a) };
        *out.add(k * 2) = (ci as f32 - mi) * scale;
        *out.add(k * 2 + 1) = (cq as f32 - mq) * scale;
        k += 1;
    }
}

fn convert_slices(items: &[&[u8]], dc_remove: bool) -> Vec<Complex32> {
    let mut first_flag: Option<u16> = None;
    for raw in items {
        if raw.len() >= 4 {
            let w0 = u16::from_le_bytes([raw[0], raw[1]]);
            let w1 = u16::from_le_bytes([raw[2], raw[3]]);
            first_flag = Some((w0 & w1) & (USB_FLAG_IQ | USB_FLAG_ORDER));
            break;
        }
    }
    let Some(first) = first_flag else {
        return Vec::new();
    };
    let i_word: usize = if first & USB_FLAG_IQ != 0 { 0 } else { 1 };
    let second_first = first & USB_FLAG_ORDER != 0;

    // Estimate the front-end DC offset from a strided subset of masked codes.
    let mut mean_i = ADC_MIDSCALE;
    let mut mean_q = ADC_MIDSCALE;
    if dc_remove {
        let mut sum_i = 0.0f64;
        let mut sum_q = 0.0f64;
        let mut count = 0usize;
        for raw in items {
            let usable = raw.len() & !3usize;
            if usable == 0 {
                continue;
            }
            let n_pairs = usable / 4;
            let mut j = 0usize;
            while j < n_pairs {
                let off = j * 4;
                let a = (u16::from_le_bytes([raw[off], raw[off + 1]]) & USB_WORD_MASK) as usize;
                let b = (u16::from_le_bytes([raw[off + 2], raw[off + 3]]) & USB_WORD_MASK) as usize;
                let pair = [a, b];
                sum_i += pair[i_word] as f64;
                sum_q += pair[1 - i_word] as f64;
                count += 1;
                j += 64;
            }
        }
        if count > 0 {
            mean_i = sum_i / count as f64;
            mean_q = sum_q / count as f64;
        }
    }
    let mi = mean_i as f32;
    let mq = mean_q as f32;
    let scale = 1.0f32 / ADC_MIDSCALE as f32;
    let total_pairs: usize = items.iter().map(|r| (r.len() & !3usize) / 4).sum();
    let mut out: Vec<Complex32> = Vec::with_capacity(total_pairs);
    // SAFETY: every slot is written by `convert_raw_span` below (all
    // `total_pairs` samples are covered) before `out` is read.
    unsafe {
        out.set_len(total_pairs);
    }
    let mut pos = 0usize;
    for raw in items {
        let usable = raw.len() & !3usize;
        if usable == 0 {
            continue;
        }
        let n_pairs = usable / 4;
        if second_first && n_pairs % (2 * PACK_SAMPLES) == 0 {
            // Adjacent packs arrive swapped: emit source pack 1 then pack 0.
            let groups = n_pairs / (2 * PACK_SAMPLES);
            for g in 0..groups {
                for p in [1usize, 0usize] {
                    let base = (g * 2 * PACK_SAMPLES + p * PACK_SAMPLES) * 4;
                    let src = &raw[base..base + PACK_SAMPLES * 4];
                    convert_raw_span(
                        src,
                        PACK_SAMPLES,
                        i_word,
                        mi,
                        mq,
                        scale,
                        &mut out[pos..pos + PACK_SAMPLES],
                    );
                    pos += PACK_SAMPLES;
                }
            }
        } else {
            convert_raw_span(
                &raw[..usable],
                n_pairs,
                i_word,
                mi,
                mq,
                scale,
                &mut out[pos..pos + n_pairs],
            );
            pos += n_pairs;
        }
    }
    debug_assert_eq!(pos, total_pairs);
    out
}

fn convert_items(items: &[Vec<u8>], dc_remove: bool) -> Vec<Complex32> {
    let refs: Vec<&[u8]> = items.iter().map(|v| v.as_slice()).collect();
    convert_slices(&refs, dc_remove)
}

fn iq_to_cu8(iq: &[Complex32]) -> Vec<u8> {
    let mut out = Vec::with_capacity(iq.len() * 2);
    for c in iq {
        out.push((c.re * 127.5 + 127.5).clamp(0.0, 255.0) as u8);
        out.push((c.im * 127.5 + 127.5).clamp(0.0, 255.0) as u8);
    }
    out
}

// ---------------------------------------------------------------------------
// Pure-Rust DSP (port of the rtltcp.py pipeline used by FobosDevice._demod_iq)
// ---------------------------------------------------------------------------
const OUT_SR: f64 = 16_000.0;
const DEMOD_SR: f64 = 240_000.0;
const WFM_DEVIATION: f64 = 75_000.0;
const DEEMPH_TAU: f64 = 50e-6;
const DECIM_TAPS_PER_PHASE: usize = 56;
const SPECTRUM_SEGMENTS: usize = 8;
const FAST_DECIM_MIN_SR: f64 = 4_000_000.0;
const FAST_DECIM_STOP_DB: f64 = 70.0;
const FAST_DECIM_FC: f64 = 105_000.0;
/// Fobos emits a waterfall row every 5 chunks by default (~15 fps).
const DEFAULT_SPECTRUM_EMIT_EVERY: usize = 5;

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

fn percentile_f64(values: &[f64], q: f64) -> f64 {
    percentile(values, q)
}

fn choose_ratio(sr: f64) -> usize {
    let base_ratio = (sr / DEMOD_SR).round_ties_even().max(1.0) as i64;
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
        let steps = (work / OUT_SR).round_ties_even();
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

fn fir_complex_valid(
    tail: &mut Vec<Complex32>,
    taps_rev: &[f32],
    input: &[Complex32],
) -> Vec<Complex32> {
    // Python pads a missing/short history with zeros (`np.zeros(len(taps) - 1)`).
    super::fastdecim::fir_complex_real_valid(tail, taps_rev, input)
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
            avg_psd: None,
            filter_cache: HashMap::new(),
            audio_cache: HashMap::new(),
            decim_phases: HashMap::new(),
            fast_key: None,
            fast_stages: Vec::new(),
            last_spectrum_emit: None,
            spectrum_min_interval: 0.0,
            spectrum_chunk_index: 0,
            spectrum_emit_every: DEFAULT_SPECTRUM_EMIT_EVERY,
            last_noise_db: None,
            compute_mode: "full".into(),
        }
    }

    /// Port of `RtltcpDevice.set_compute_mode` as used by FobosDevice.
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
            // Audio/filter state was idle while this receiver only fed the
            // panorama; start its demodulator cleanly when it becomes the VFO.
            self.reset_tails();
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

    /// `_reset_spectrum_filters`: drop the averaged waterfall PSD.
    fn reset_filters(&mut self) {
        self.avg_psd = None;
    }

    fn reset_tails(&mut self) {
        self.iq_tail.clear();
        self.decim_tail.clear();
        self.base_tail.clear();
        self.audio_tail.clear();
        self.mix_phase = 0.0;
        for stage in self.fast_stages.iter_mut() {
            stage.reset();
        }
    }

    /// `_reset_iq_state`: stream continuity state + spectrum chunk counter.
    fn reset_iq_state(&mut self) {
        self.reset_tails();
        self.mix_phase = 0.0;
        self.spectrum_chunk_index = 0;
    }

    fn clear_caches(&mut self) {
        self.filter_cache.clear();
        self.audio_cache.clear();
        self.fast_key = None;
        self.fast_stages.clear();
    }

    fn filter_taps(&mut self, cutoff_hz: f64, rate: f64) -> Vec<f32> {
        let cutoff = cutoff_hz.max(500.0).min(rate * 0.45);
        let order = self.effective_order();
        let window = self.filter_window.clone();
        let key = (
            (cutoff / 50.0).round_ties_even() as i64,
            rate.round_ties_even() as i64,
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
        let key = ((cutoff / 50.0).round_ties_even() as i64, rate.round_ties_even() as i64);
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

    fn decimate(
        &mut self,
        iq: &[Complex32],
        offset: f64,
        want_spectrum_shift: Option<(f64, f64)>,
    ) -> (Vec<Complex32>, f64) {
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
            let t_fast = Instant::now();
            let mut out: Vec<Complex32> = Vec::new();
            let first_rate = sr / self.fast_stages[0].factor() as f64;
            let mut first = true;
            for (i, stage) in self.fast_stages.iter_mut().enumerate() {
                let next = stage.process(if first { iq } else { &out });
                first = false;
                out = next;
                if i == 0 && offset != 0.0 {
                    mix_residual(&mut out, first_rate, offset, &mut self.mix_phase);
                }
            }
            crate::prof::add(crate::prof::FOBOS_FASTDECIM, t_fast.elapsed());
            let _ = want_spectrum_shift;
            return (out, sr / ratio as f64);
        }
        let phases = self.decim_phases.entry(ratio).or_insert_with(|| {
            let cutoff = 105_000.0f64.min((sr / ratio as f64) * 0.45);
            let fc = cutoff / sr;
            let length = ratio * DECIM_TAPS_PER_PHASE;
            let w = kaiser(length, 9.0);
            let mut h: Vec<f64> = (0..length)
                .map(|i| {
                    2.0 * fc * sinc(2.0 * fc * (i as f64 - (length as f64 - 1.0) / 2.0)) * w[i]
                })
                .collect();
            let sum: f64 = h.iter().sum();
            for v in h.iter_mut() {
                *v /= sum;
            }
            (0..ratio)
                .map(|p| {
                    h[p..]
                        .iter()
                        .step_by(ratio)
                        .map(|v| *v as f32)
                        .collect()
                })
                .collect()
        });
        let total_taps = ratio * phases.iter().map(|p| p.len()).max().unwrap_or(0);
        let keep = total_taps.saturating_sub(1);
        let mut buf = Vec::with_capacity(keep + iq.len());
        // Python zero-pads the decimator history to total_taps - 1 samples.
        if self.decim_tail.len() == keep {
            buf.extend_from_slice(&self.decim_tail);
        } else {
            buf.resize(keep, Complex32::new(0.0, 0.0));
        }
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
        self.decim_tail = buf[buf.len() - keep..].to_vec();
        (out, sr / ratio as f64)
    }

    fn downconvert_decimate(&mut self, iq: &[Complex32]) -> (Vec<Complex32>, f64) {
        let sr = self.sample_rate as f64;
        let offset = self.offset_hz as f64;
        if sr < FAST_DECIM_MIN_SR || offset == 0.0 {
            if offset != 0.0 {
                let mut data = iq.to_vec();
                mix_iq(&mut data, sr, offset, &mut self.mix_phase);
                return self.decimate(&data, 0.0, None);
            }
            return self.decimate(iq, 0.0, None);
        }
        self.decimate(iq, offset, None)
    }

    /// Welch PSD panorama + channel noise estimate + raw PSD in dBFS.
    fn spectrum(&mut self, iq: &[Complex32]) -> (Vec<u8>, Option<f64>, Option<Vec<f32>>) {
        let _t_spectrum = crate::prof::Timer::start(crate::prof::FOBOS_SPECTRUM);
        let n = self.bins;
        let Some(psd) = fftshift_psd(iq, n) else {
            return (Vec::new(), None, None);
        };
        let segments = (iq.len() / n).min(SPECTRUM_SEGMENTS);
        let win = super::fastdecim::cached_hanning(n);
        let cg = win.iter().sum::<f64>() / n as f64;
        let noise_db;
        {
            let p_low = percentile_f64(&psd, 3.0);
            let noise_factor = win.iter().map(|w| w * w).sum::<f64>() / n as f64 / (cg * cg);
            let bandwidth = self.effective_bandwidth() as f64;
            let df = (2.0 * segments as f64).max(2.0);
            let z_low = -1.8807936081512509;
            let base_q = 1.0 - 2.0 / (9.0 * df) + z_low * (2.0 / (9.0 * df)).sqrt();
            let q_low = df * base_q * base_q * base_q;
            let noise_mean_bin = p_low * (df / q_low.max(1e-9));
            let noise_power = noise_mean_bin
                * (bandwidth * n as f64 / self.sample_rate as f64)
                / noise_factor.max(1e-9);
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
        let db: Vec<f32> = disp
            .iter()
            .map(|p| (10.0 * (p + 1e-18).log10()) as f32)
            .collect();
        let psd_db = Some(db.clone());
        let rel: Vec<f32> = if self.wf_flatten {
            let base = flatten_baseline(&db);
            let mut r: Vec<f32> = db.iter().zip(base.iter()).map(|(a, b)| a - b).collect();
            let med =
                percentile_f64(&r.iter().map(|v| *v as f64).collect::<Vec<_>>(), 50.0) as f32;
            for v in r.iter_mut() {
                *v -= med;
            }
            r
        } else {
            let med = percentile_f64(&db.iter().map(|v| *v as f64).collect::<Vec<_>>(), 50.0)
                as f32;
            db.iter().map(|v| *v - med).collect()
        };
        let span = (SPECTRUM_HI_DB - SPECTRUM_LO_DB) as f32;
        let pano: Vec<u8> = rel
            .iter()
            .map(|r| (((*r - SPECTRUM_LO_DB as f32) / span) * 255.0).clamp(0.0, 255.0) as u8)
            .collect();
        (pano, noise_db, psd_db)
    }

    /// Fobos `_demod_iq`: `iq` is the full-rate normalised complex baseband.
    fn demod_iq(&mut self, iq: Vec<Complex32>) -> AudioChunk {
        self.demod_iq_ref(&iq)
    }

    /// Borrowing form of `_demod_iq` so callers can share the input block
    /// (e.g. attach it to the chunk as `raw_iq` without a deep copy).
    fn demod_iq_ref(&mut self, iq: &[Complex32]) -> AudioChunk {
        let sr = self.sample_rate as f64;
        if self.compute_mode == "skip" {
            // Only feeding raw IQ to the UVD decoder or being drained.
            return AudioChunk {
                pcm: Vec::new(),
                rssi: -100.0,
                ts: now_ts(),
                ..Default::default()
            };
        }
        // spectrum gating
        let mut spectrum: Vec<u8> = Vec::new();
        let noise_db: Option<f64>;
        let mut psd_db: Option<Vec<f32>> = None;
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
            let (pano, nd, psd) = self.spectrum(iq);
            spectrum = pano;
            noise_db = nd;
            psd_db = psd;
            self.last_noise_db = noise_db;
        } else {
            noise_db = self.last_noise_db;
        }
        let bins = if spectrum.is_empty() { 0 } else { self.bins };
        if self.compute_mode == "spectrum" {
            // Panorama-only receiver: the wideband scanner demodulates the
            // virtual channels from the shared raw IQ block; only compute the
            // full-rate power for the level meter.
            let power = super::fastdecim::mean_power(iq);
            let rssi = 10.0 * (power + 1e-12).log10();
            return AudioChunk {
                pcm: Vec::new(),
                rssi,
                ts: now_ts(),
                spectrum: if spectrum.is_empty() { None } else { Some(spectrum) },
                spectrum_bins: bins,
                spectrum_span_hz: sr,
                noise_db,
                psd_db,
                psd_span_hz: sr,
                ..Default::default()
            };
        }

        let (mut iq_dec, work_rate) = self.downconvert_decimate(iq);
        let bandwidth = self.effective_bandwidth();
        let cutoff = bandwidth as f64 / 2.0;
        if cutoff < work_rate * 0.44 {
            let taps = self.filter_taps(cutoff, work_rate);
            let taps_rev: Vec<f32> = taps.iter().rev().cloned().collect();
            let _t_fir = crate::prof::Timer::start(crate::prof::FOBOS_FIR);
            iq_dec = fir_complex_valid(&mut self.iq_tail, &taps_rev, &iq_dec);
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
        let has_spec = !spectrum.is_empty();
        if is_digital(&self.mode) {
            let disc = self.discriminator_pcm(&iq_dec, work_rate);
            return AudioChunk {
                pcm: Vec::new(),
                rssi,
                ts,
                spectrum: if has_spec { Some(spectrum) } else { None },
                spectrum_bins: bins,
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
        let decim = ((work_rate / OUT_SR).round_ties_even() as usize).max(1);
        let mut audio: Vec<f32>;
        if self.filter_audio && !base.is_empty() && base.len() + self.base_tail.len() >= decim
        {
            // Python `_audio_filter_decimate_fast`: evaluate the audio FIR only
            // at the kept 16 kHz output positions, keeping the zero-padded
            // history (audio_tail) and the filtered leftover (base_tail).
            let acut = (bandwidth as f64 * 0.45).clamp(2700.0, 7200.0);
            let taps = self.audio_taps(acut, work_rate);
            let taps_rev: Vec<f32> = taps.iter().rev().cloned().collect();
            let order = taps_rev.len();
            let tail_len = order - 1;
            let prev_tail: Vec<f32> = if self.audio_tail.len() == tail_len {
                std::mem::take(&mut self.audio_tail)
            } else {
                vec![0.0f32; tail_len]
            };
            let base_f = std::mem::take(&mut base);
            let mut buf: Vec<f32> = Vec::with_capacity(tail_len + base_f.len());
            buf.extend_from_slice(&prev_tail);
            buf.extend_from_slice(&base_f);
            self.audio_tail = buf[buf.len() - tail_len..].to_vec();
            let m = base_f.len();
            let prev_left = std::mem::take(&mut self.base_tail);
            let r = prev_left.len();
            let total = r + m;
            let n = total / decim;
            audio = Vec::with_capacity(n);
            let fir_at = |off: usize| -> f32 {
                let mut s = 0.0f32;
                let win = &buf[off..off + order];
                for (k, c) in taps_rev.iter().enumerate() {
                    s += win[k] * c;
                }
                s
            };
            if n > 0 {
                if r > 0 {
                    audio.push(prev_left[0]);
                    for j in 0..n - 1 {
                        audio.push(fir_at(decim - r + decim * j));
                    }
                } else {
                    for j in 0..n {
                        audio.push(fir_at(decim * j));
                    }
                }
            }
            let remainder = total - n * decim;
            if remainder > 0 {
                let start = m - remainder;
                let mut leftover = Vec::with_capacity(remainder);
                for q in 0..remainder {
                    leftover.push(fir_at(start + q));
                }
                self.base_tail = leftover;
            } else {
                self.base_tail.clear();
            }
        } else {
            if self.filter_audio && !base.is_empty() {
                // Python `_filter_audio_lowpass`: stateful low-pass, zero-padded
                // history of len(taps) - 1.
                let acut = (bandwidth as f64 * 0.45).clamp(2700.0, 7200.0);
                let taps = self.audio_taps(acut, work_rate);
                let taps_rev: Vec<f32> = taps.iter().rev().cloned().collect();
                let order = taps_rev.len();
                let tail_len = order - 1;
                let mut buf: Vec<f32> = Vec::with_capacity(tail_len + base.len());
                if self.audio_tail.len() == tail_len {
                    buf.extend_from_slice(&self.audio_tail);
                } else {
                    buf.resize(tail_len, 0.0);
                }
                buf.extend_from_slice(&base);
                self.audio_tail = buf[buf.len() - tail_len..].to_vec();
                let mut out = Vec::with_capacity(base.len());
                for n0 in 0..base.len() {
                    let mut s = 0.0f32;
                    let win = &buf[n0..n0 + order];
                    for (k, c) in taps_rev.iter().enumerate() {
                        s += win[k] * c;
                    }
                    out.push(s);
                }
                base = out;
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
                spectrum: if has_spec { Some(spectrum) } else { None },
                spectrum_bins: bins,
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
            spectrum: if has_spec { Some(spectrum) } else { None },
            spectrum_bins: bins,
            spectrum_span_hz: sr,
            noise_db,
            psd_db,
            psd_span_hz: sr,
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
        let n16 = ((n as f64 * 16000.0 / work_rate).round_ties_even() as usize).max(1);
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

// ---------------------------------------------------------------------------
// Device state
// ---------------------------------------------------------------------------
struct FobosInner {
    dev_id: String,
    serial: Mutex<String>,
    info: Mutex<SdrInfo>,
    limits: Mutex<Limits>,
    hw_revision: Mutex<String>,
    fw_version: Mutex<String>,
    fw_build: Mutex<String>,
    #[allow(dead_code)]
    manufacturer: Mutex<String>,
    #[allow(dead_code)]
    product: Mutex<String>,
    libusb_path: Mutex<String>,
    usb: Mutex<Option<Arc<UsbStream>>>,
    dsp: Mutex<Dsp>,
    gain_db: Mutex<Option<f64>>,
    /// Current hardware stages: (LNA code 0..3, VGA code 0..31 = 2 dB steps).
    gain_state: Mutex<(i32, i32)>,
    baseband_filter_hz: Mutex<Option<u32>>,
    opened: AtomicBool,
    closing: AtomicBool,
    last_error: Mutex<String>,
    logged_error: Mutex<String>,
    stream_fail: Mutex<Option<String>>,
    transfer_samples: AtomicUsize,
    read_lock: tokio::sync::Mutex<()>,
    want_iq_cu8: AtomicBool,
    wideband_iq: AtomicBool,
}

impl FobosInner {
    fn current_shared(&self) -> Option<Arc<StreamShared>> {
        let stream = self
            .usb
            .lock()
            .unwrap_or_else(|e| e.into_inner())
            .clone()?;
        let reader = stream.reader.lock().unwrap_or_else(|e| e.into_inner());
        reader.as_ref().map(|r| r.shared.clone())
    }

    fn apply_rate_metadata(&self, rate: u32) {
        self.dsp.lock().unwrap_or_else(|e| e.into_inner()).sample_rate = rate;
        let max_rate = self
            .limits
            .lock()
            .unwrap_or_else(|e| e.into_inner())
            .max_rate;
        {
            let mut info = self.info.lock().unwrap_or_else(|e| e.into_inner());
            info.sample_rate = rate as u64;
            info.max_sample_rate = max_rate as u64;
        }
        let (transfer_samples, _) = rate_sizes(rate);
        self.transfer_samples.store(transfer_samples, Ordering::SeqCst);
    }
}

fn fobos_filter_choices(limits: &Limits, current: Option<u32>) -> Vec<u32> {
    let limit = ((limits.max_rate as f64) * 0.9) as u32;
    let mut choices: Vec<u32> = FILTER_PRESETS
        .iter()
        .copied()
        .filter(|v| *v <= limit)
        .collect();
    if let Some(hz) = current {
        if !choices.contains(&hz) {
            choices.push(hz);
            choices.sort_unstable();
        }
    }
    if choices.is_empty() {
        choices.push(limit);
    }
    choices
}

fn apply_gain_sync(inner: &FobosInner, stream: &Arc<UsbStream>) {
    let (code, vga) = *inner.gain_state.lock().unwrap_or_else(|e| e.into_inner());
    let _ = stream.send_cmd_ignore(CMD_SET_LNA, code as u16);
    let _ = stream.send_cmd_ignore(CMD_SET_VGA, vga as u16);
}

/// Find the first agile Fobos SDR (optionally matching `serial_filter`) and open it.
fn find_and_open_device(
    lib: &LibUsb,
    ctx: *mut c_void,
    serial_filter: &str,
) -> Result<(*mut c_void, Option<UsbDeviceDescriptor>, i32), String> {
    let mut list: *mut *mut c_void = null_mut();
    let count = unsafe { (lib.get_device_list)(ctx, &mut list) };
    if count <= 0 || list.is_null() {
        return Err("No Fobos SDR device found".into());
    }
    let mut found = false;
    let mut stock = false;
    let mut handle: *mut c_void = null_mut();
    let mut chosen: Option<UsbDeviceDescriptor> = None;
    let mut chosen_speed: i32 = 0;
    let mut open_err: Option<String> = None;
    {
        let devices = unsafe { std::slice::from_raw_parts(list, count as usize) };
        for &dev in devices {
            let mut desc = UsbDeviceDescriptor::default();
            if unsafe { (lib.get_device_descriptor)(dev, &mut desc) } != 0 {
                continue;
            }
            if desc.id_vendor != FOBOS_VENDOR || desc.id_product != FOBOS_PRODUCT {
                continue;
            }
            found = true;
            if desc.bcd_device != FOBOS_BCD_AGILE {
                stock = true;
                continue;
            }
            if !serial_filter.is_empty() {
                let mut h: *mut c_void = null_mut();
                if unsafe { (lib.open)(dev, &mut h) } != 0 {
                    continue;
                }
                let serial = read_string(lib, h, desc.i_serial_number);
                unsafe { (lib.close)(h) };
                if !serial.is_empty() && !serial.eq_ignore_ascii_case(serial_filter) {
                    continue;
                }
            }
            let rc = unsafe { (lib.open)(dev, &mut handle) };
            if rc != 0 {
                handle = null_mut();
                open_err = Some(format!("Fobos open failed: {}", lib.error_text(rc)));
                break;
            }
            if let Some(speed_fn) = lib.get_device_speed {
                chosen_speed = unsafe { speed_fn(dev) };
            }
            chosen = Some(desc);
            break;
        }
    }
    unsafe { (lib.free_device_list)(list, 1) };
    if let Some(e) = open_err {
        return Err(e);
    }
    if handle.is_null() {
        if stock {
            return Err(
                "Fobos SDR runs the stock firmware; the agile firmware (v3.0+) is required"
                    .into(),
            );
        }
        if !found {
            return Err("No Fobos SDR device found".into());
        }
        if !serial_filter.is_empty() {
            return Err(format!("Fobos SDR with serial {serial_filter:?} not found"));
        }
        return Err("Fobos SDR could not be opened (busy or no permission)".into());
    }
    Ok((handle, chosen, chosen_speed))
}

fn open_sync(inner: &Arc<FobosInner>) -> Result<(), String> {
    if inner.opened.load(Ordering::SeqCst) && inner.usb.lock().unwrap().is_some() {
        return Ok(());
    }
    inner.closing.store(false, Ordering::SeqCst);
    *inner.stream_fail.lock().unwrap_or_else(|e| e.into_inner()) = None;
    inner
        .dsp
        .lock()
        .unwrap_or_else(|e| e.into_inner())
        .reset_iq_state();

    let lib = load_libusb()?;
    *inner.libusb_path.lock().unwrap_or_else(|e| e.into_inner()) = lib.path.clone();

    let mut ctx: *mut c_void = null_mut();
    let rc = unsafe { (lib.init)(&mut ctx) };
    if rc != 0 || ctx.is_null() {
        return Err(format!("libusb init failed: {}", lib.error_text(rc)));
    }

    let mut handle: *mut c_void = null_mut();
    let mut chosen_desc: Option<UsbDeviceDescriptor> = None;
    let mut chosen_speed: i32 = 0;
    let fd_env = std::env::var("SDRSCAN_FOBOS_USB_FD")
        .ok()
        .or_else(|| std::env::var("FOBOS_USB_FD").ok())
        .and_then(|s| s.trim().parse::<i64>().ok());
    let opened_handle: Result<(), String> = (|| {
        if let Some(fd) = fd_env {
            let Some(wrap) = lib.wrap_sys_device else {
                return Err(
                    "SDRSCAN_FOBOS_USB_FD is set but libusb_wrap_sys_device is unavailable".into(),
                );
            };
            let rc = unsafe { wrap(ctx, fd as i32 as isize, &mut handle) };
            if rc != 0 || handle.is_null() {
                handle = null_mut();
                return Err(format!("Fobos wrap usb fd {fd} failed: {}", lib.error_text(rc)));
            }
            return Ok(());
        }
        let serial_filter = inner.serial.lock().unwrap_or_else(|e| e.into_inner()).clone();
        let (h, desc, speed) = find_and_open_device(&lib, ctx, &serial_filter)?;
        handle = h;
        chosen_desc = desc;
        chosen_speed = speed;
        Ok(())
    })();
    if let Err(e) = opened_handle {
        unsafe { (lib.exit)(ctx) };
        return Err(e);
    }

    // Wrapped handles have no descriptor from enumeration: fetch it.
    let mut desc = chosen_desc;
    if desc.is_none() || chosen_speed == 0 {
        if let Some(get_device) = lib.get_device {
            let dev = unsafe { get_device(handle) };
            if !dev.is_null() {
                if desc.is_none() {
                    let mut d = UsbDeviceDescriptor::default();
                    if unsafe { (lib.get_device_descriptor)(dev, &mut d) } == 0 {
                        desc = Some(d);
                    }
                }
                if chosen_speed == 0 {
                    if let Some(speed_fn) = lib.get_device_speed {
                        chosen_speed = unsafe { speed_fn(dev) };
                    }
                }
            }
        }
    }

    let rc = unsafe { (lib.claim_interface)(handle, 0) };
    if rc != 0 {
        let msg = format!("Fobos claim interface failed: {}", lib.error_text(rc));
        unsafe { (lib.close)(handle) };
        unsafe { (lib.exit)(ctx) };
        return Err(msg);
    }

    let stream = Arc::new(UsbStream {
        lib: lib.clone(),
        ctx: ctx as usize,
        handle: handle as usize,
        ctrl_lock: Mutex::new(()),
        reader: Mutex::new(None),
    });

    let serial_seen = read_string(&lib, handle, desc.map(|d| d.i_serial_number).unwrap_or(3));
    let mfg = read_string(&lib, handle, desc.map(|d| d.i_manufacturer).unwrap_or(1));
    let prod = read_string(&lib, handle, desc.map(|d| d.i_product).unwrap_or(2));

    let hw_revision = {
        let s = stream.read_info(INFO_HW_REVISION);
        if s.is_empty() {
            "3.0.0".to_string()
        } else {
            s
        }
    };
    let fw_version = stream.read_info(INFO_FW_VERSION);
    let fw_build = stream.read_info(INFO_FW_BUILD);
    let hw_major = parse_hw_major(&hw_revision);
    let mut limits = if (2..=4).contains(&hw_major) {
        limits_for(hw_major)
    } else {
        eprintln!(
            "[fobos] hw revision {hw_revision} is not known; using rev 3 limits"
        );
        limits_for(3)
    };
    let bcd_usb = desc.map(|d| d.bcd_usb).unwrap_or(0);
    if usb_link_is_usb2(chosen_speed, bcd_usb) {
        limit_limits_for_usb_link(&mut limits, chosen_speed, bcd_usb);
        eprintln!(
            "[fobos] USB 2 link (speed={chosen_speed}, bcdUSB=0x{bcd_usb:04x}): limiting IQ sample rate to {} MS/s",
            limits.max_rate / 1_000_000
        );
    }
    *inner.hw_revision.lock().unwrap_or_else(|e| e.into_inner()) = hw_revision.clone();
    *inner.fw_version.lock().unwrap_or_else(|e| e.into_inner()) = fw_version.clone();
    *inner.fw_build.lock().unwrap_or_else(|e| e.into_inner()) = fw_build.clone();
    if !mfg.is_empty() {
        *inner.manufacturer.lock().unwrap_or_else(|e| e.into_inner()) = mfg;
    }
    if !prod.is_empty() {
        *inner.product.lock().unwrap_or_else(|e| e.into_inner()) = prod;
    }

    let effective_serial = if !serial_seen.is_empty() {
        *inner.serial.lock().unwrap_or_else(|e| e.into_inner()) = serial_seen.clone();
        serial_seen
    } else {
        inner.serial.lock().unwrap_or_else(|e| e.into_inner()).clone()
    };
    let new_id = if !effective_serial.is_empty() {
        format!("fobos-{effective_serial}")
    } else {
        inner.dev_id.clone()
    };
    let new_name = if !effective_serial.is_empty() {
        format!("Fobos SDR {effective_serial}")
    } else {
        "Fobos SDR".to_string()
    };

    let rate = normalize_rate(
        &limits,
        inner.dsp.lock().unwrap_or_else(|e| e.into_inner()).sample_rate,
    );
    *inner.limits.lock().unwrap_or_else(|e| e.into_inner()) = limits.clone();
    let gain_now = *inner.gain_db.lock().unwrap_or_else(|e| e.into_inner());
    {
        let mut info = inner.info.lock().unwrap_or_else(|e| e.into_inner());
        info.id = new_id;
        info.name = new_name.clone();
        info.driver = "fobos".into();
        info.tuner = "Fobos SDR".into();
        info.min_freq = limits.min_freq;
        info.max_freq = limits.max_freq;
        info.max_sample_rate = limits.max_rate as u64;
        info.sample_rate = rate as u64;
        info.gain_db = gain_now.map(round1);
    }
    inner.apply_rate_metadata(rate);

    let freq = {
        let f = inner.dsp.lock().unwrap_or_else(|e| e.into_inner()).freq;
        if f != 0 {
            f
        } else {
            100_000_000
        }
    };

    let init_res: Result<(), String> = (|| {
        let filter = *inner
            .baseband_filter_hz
            .lock()
            .unwrap_or_else(|e| e.into_inner());
        stream.send_cmd(CMD_OPEN, 0)?;
        if filter.is_none() {
            stream.send_u64(CMD_SET_AUTO_BANDWIDTH, (0.9 * 1024.0) as u64)?;
        }
        stream.send_u64(CMD_SET_SAMPLE_RATE, rate as u64)?;
        if let Some(hz) = filter {
            stream.send_u64(CMD_SET_BANDWIDTH, hz as u64)?;
        }
        stream.send_u64(CMD_SET_FREQUENCY, freq)?;
        apply_gain_sync(inner, &stream);
        Ok(())
    })();
    if let Err(e) = init_res {
        unsafe { (lib.release_interface)(handle, 0) };
        unsafe { (lib.close)(handle) };
        unsafe { (lib.exit)(ctx) };
        return Err(e);
    }

    inner
        .dsp
        .lock()
        .unwrap_or_else(|e| e.into_inner())
        .freq = freq;
    inner.opened.store(true, Ordering::SeqCst);
    {
        let mut info = inner.info.lock().unwrap_or_else(|e| e.into_inner());
        info.connected = true;
        info.gain_db = gain_now.map(round1);
    }
    *inner.usb.lock().unwrap_or_else(|e| e.into_inner()) = Some(stream.clone());

    if let Err(e) = start_reader(inner, &stream) {
        stop_reader(&stream);
        let _ = stream.send_cmd_ignore(CMD_STOP, 0);
        let _ = stream.send_cmd_ignore(CMD_CLOSE, 0);
        unsafe { (lib.release_interface)(handle, 0) };
        unsafe { (lib.close)(handle) };
        unsafe { (lib.exit)(ctx) };
        *inner.usb.lock().unwrap_or_else(|e| e.into_inner()) = None;
        inner.opened.store(false, Ordering::SeqCst);
        inner
            .info
            .lock()
            .unwrap_or_else(|e| e.into_inner())
            .connected = false;
        return Err(e);
    }

    eprintln!(
        "[fobos] connected to Fobos SDR: {new_name} (hw {hw_revision}, fw {} {}, serial {effective_serial}, {:.3} MS/s)",
        fw_version,
        fw_build,
        rate as f64 / 1e6
    );
    Ok(())
}

fn close_sync(inner: &FobosInner) {
    let stream = inner.usb.lock().unwrap_or_else(|e| e.into_inner()).take();
    if let Some(stream) = stream {
        stop_reader(&stream);
        let _ = stream.send_cmd_ignore(CMD_STOP, 0);
        let _ = stream.send_cmd_ignore(CMD_CLOSE, 0);
        let handle = stream.handle as *mut c_void;
        let ctx = stream.ctx as *mut c_void;
        unsafe { (stream.lib.release_interface)(handle, 0) };
        unsafe { (stream.lib.close)(handle) };
        unsafe { (stream.lib.exit)(ctx) };
    }
    inner.opened.store(false, Ordering::SeqCst);
}

// ---------------------------------------------------------------------------
// Public device
// ---------------------------------------------------------------------------
/// RigExpert Fobos SDR (hw rev 2.x/3.x with agile firmware, rev 4.x).
pub struct FobosDevice {
    inner: Arc<FobosInner>,
}

impl FobosDevice {
    pub fn new(serial: &str, sample_rate: u32) -> Self {
        Self::new_with_id("fobos0", serial, sample_rate)
    }

    pub fn new_with_id(dev_id: &str, serial: &str, sample_rate: u32) -> Self {
        let rate = if sample_rate == 0 {
            8_000_000
        } else {
            sample_rate.clamp(8_000_000, 64_000_000)
        };
        let info = SdrInfo {
            id: dev_id.into(),
            name: "Fobos SDR".into(),
            driver: "fobos".into(),
            min_freq: 50_000_000,
            max_freq: 8_800_000_000,
            sample_rate: rate as u64,
            connected: false,
            tuner: "Fobos SDR".into(),
            max_sample_rate: 50_000_000,
            gain_db: None,
        };
        let (transfer_samples, _) = rate_sizes(rate);
        let (init_lna, init_vga) = gain_codes(&limits_for(3), None);
        Self {
            inner: Arc::new(FobosInner {
                dev_id: dev_id.into(),
                serial: Mutex::new(serial.trim().to_string()),
                info: Mutex::new(info),
                limits: Mutex::new(limits_for(3)),
                hw_revision: Mutex::new(String::new()),
                fw_version: Mutex::new(String::new()),
                fw_build: Mutex::new(String::new()),
                manufacturer: Mutex::new("RigExpert".into()),
                product: Mutex::new("Fobos SDR".into()),
                libusb_path: Mutex::new(String::new()),
                usb: Mutex::new(None),
                dsp: Mutex::new(Dsp::new(rate)),
                gain_db: Mutex::new(None),
                gain_state: Mutex::new((init_lna, init_vga)),
                baseband_filter_hz: Mutex::new(None),
                opened: AtomicBool::new(false),
                closing: AtomicBool::new(false),
                last_error: Mutex::new(String::new()),
                logged_error: Mutex::new(String::new()),
                stream_fail: Mutex::new(None),
                transfer_samples: AtomicUsize::new(transfer_samples),
                read_lock: tokio::sync::Mutex::new(()),
                want_iq_cu8: AtomicBool::new(false),
                wideband_iq: AtomicBool::new(false),
            }),
        }
    }

    /// Let the wideband scanner reuse this receiver's complex IQ blocks.
    pub fn set_wideband_iq_enabled(&self, enabled: bool) {
        self.inner.wideband_iq.store(enabled, Ordering::SeqCst);
    }

    /// Select how much DSP this receiver runs: "full" (audio + spectrum),
    /// "spectrum" (panorama/PSD + raw IQ only) or "skip" (no DSP at all).
    pub fn set_compute_mode(&self, mode: &str) {
        self.inner
            .dsp
            .lock()
            .unwrap_or_else(|e| e.into_inner())
            .set_compute_mode(mode);
    }

    /// Nearest hardware-supported sample rate for the current board limits.
    pub fn normalize_sample_rate(&self, hz: u32) -> u32 {
        let limits = self
            .inner
            .limits
            .lock()
            .unwrap_or_else(|e| e.into_inner())
            .clone();
        normalize_rate(&limits, hz)
    }

    /// Last error text from open/configure failures.
    pub fn take_error(&self) -> String {
        self.inner
            .last_error
            .lock()
            .unwrap_or_else(|e| e.into_inner())
            .clone()
    }
}

#[async_trait]
impl SdrDevice for FobosDevice {
    fn set_wideband_iq_enabled(&self, enabled: bool) {
        FobosDevice::set_wideband_iq_enabled(self, enabled);
    }
    fn set_compute_mode(&self, mode: &str) {
        FobosDevice::set_compute_mode(self, mode);
    }
    fn input_iq_scale(&self) -> f64 {
        // `raw_iq` shares the normalised +-1 conversion output.
        1.0
    }
    fn normalize_sample_rate(&self, hz: u32) -> u32 {
        FobosDevice::normalize_sample_rate(self, hz)
    }
    fn info(&self) -> SdrInfo {
        self.inner
            .info
            .lock()
            .unwrap_or_else(|e| e.into_inner())
            .clone()
    }

    fn sample_rate(&self) -> u32 {
        self.inner
            .dsp
            .lock()
            .unwrap_or_else(|e| e.into_inner())
            .sample_rate
    }

    fn last_error(&self) -> String {
        self.inner
            .last_error
            .lock()
            .unwrap_or_else(|e| e.into_inner())
            .clone()
    }

    async fn open(&self) -> Result<(), String> {
        let inner = self.inner.clone();
        let res = tokio::task::spawn_blocking(move || open_sync(&inner))
            .await
            .map_err(|e| e.to_string());
        let res = match res {
            Ok(r) => r,
            Err(e) => Err(e),
        };
        match &res {
            Ok(()) => {
                *self
                    .inner
                    .last_error
                    .lock()
                    .unwrap_or_else(|e| e.into_inner()) = String::new();
                *self
                    .inner
                    .logged_error
                    .lock()
                    .unwrap_or_else(|e| e.into_inner()) = String::new();
            }
            Err(e) => {
                *self
                    .inner
                    .last_error
                    .lock()
                    .unwrap_or_else(|e| e.into_inner()) = e.clone();
                // The scan engine only prints a generic retry message; surface
                // the actual reason here (once per distinct error so the retry
                // loop does not flood the log).
                let mut logged = self
                    .inner
                    .logged_error
                    .lock()
                    .unwrap_or_else(|e| e.into_inner());
                if *logged != *e {
                    eprintln!("[fobos] open failed: {e}");
                    *logged = e.clone();
                }
            }
        }
        res
    }

    async fn close(&self) -> Result<(), String> {
        let inner = self.inner.clone();
        if inner.closing.load(Ordering::SeqCst)
            && inner.usb.lock().unwrap_or_else(|e| e.into_inner()).is_none()
        {
            return Ok(());
        }
        inner.closing.store(true, Ordering::SeqCst);
        inner
            .info
            .lock()
            .unwrap_or_else(|e| e.into_inner())
            .connected = false;
        inner.opened.store(false, Ordering::SeqCst);
        // Wake any read() waiting for USB data so it can finish before the
        // transfer buffers are freed.
        if let Some(shared) = inner.current_shared() {
            signal_stop(&shared);
        }
        let guard = inner.read_lock.lock().await;
        let bg = inner.clone();
        let _ = tokio::task::spawn_blocking(move || {
            close_sync(&bg);
            let mut dsp = bg.dsp.lock().unwrap_or_else(|e| e.into_inner());
            dsp.freq = 0;
            dsp.offset_hz = 0;
            dsp.mix_phase = 0.0;
            dsp.reset_iq_state();
            dsp.reset_filters();
            dsp.deemph = 0.0;
        })
        .await;
        drop(guard);
        inner.closing.store(false, Ordering::SeqCst);
        Ok(())
    }

    async fn tune(&self, freq: u64, mode: &str) -> Result<(), String> {
        let inner = self.inner.clone();
        let changed = {
            let mut dsp = inner.dsp.lock().unwrap_or_else(|e| e.into_inner());
            if dsp.mode != mode {
                dsp.deemph = 0.0;
                dsp.base_tail.clear();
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
        if changed {
            let stream = inner
                .usb
                .lock()
                .unwrap_or_else(|e| e.into_inner())
                .clone()
                .ok_or_else(|| "Fobos device is not open".to_string())?;
            tokio::task::spawn_blocking(move || -> Result<(), String> {
                // The first control transfer right after streaming starts can transiently fail
                // with LIBUSB_ERROR_IO on real Fobos SDR hardware; retry briefly.
                let mut last = String::new();
                for attempt in 0..8 {
                    match stream.send_u64(CMD_SET_FREQUENCY, freq) {
                        Ok(()) => return Ok(()),
                        Err(e) => {
                            let retry = e.contains("LIBUSB_ERROR_IO") || e.contains("LIBUSB_ERROR_BUSY");
                            last = e;
                            if attempt < 7 && retry {
                                std::thread::sleep(std::time::Duration::from_millis(40));
                                continue;
                            }
                            break;
                        }
                    }
                }
                Err(last)
            })
            .await
            .map_err(|e| e.to_string())??;
        }
        Ok(())
    }

    async fn read(&self) -> Result<AudioChunk, String> {
        let inner = self.inner.clone();
        let _guard = inner.read_lock.lock().await;
        if let Some(f) = inner
            .stream_fail
            .lock()
            .unwrap_or_else(|e| e.into_inner())
            .clone()
        {
            return Err(f);
        }
        let shared = inner
            .current_shared()
            .ok_or_else(|| "Fobos device is not open".to_string())?;
        let chunk_bytes = inner.transfer_samples.load(Ordering::SeqCst) * 4;
        let bg = inner.clone();
        tokio::task::spawn_blocking(move || -> Result<AudioChunk, String> {
            let t_read = Instant::now();
            let items = take_chunk_items(&shared, chunk_bytes)?;
            // Convert straight out of the completed USB transfer buffers while
            // they are still ours (like the Python worker), then hand them
            // straight back to libusb: no intermediate raw byte copy.
            let t_conv = Instant::now();
            let iq = {
                let st = shared.state.lock().unwrap_or_else(|e| e.into_inner());
                let mut refs: Vec<&[u8]> = Vec::with_capacity(items.len());
                for &(idx, len) in &items {
                    match st.buffers.get(idx) {
                        Some(buf) => {
                            let usable = len.min(buf.len()) & !3usize;
                            refs.push(&buf[..usable]);
                        }
                        None => refs.push(&[]),
                    }
                }
                convert_slices(&refs, true)
            };
            let conv_elapsed = t_conv.elapsed();
            release_items(&shared, &items);
            let ingest_elapsed = t_read.elapsed();
            crate::prof::add(crate::prof::FOBOS_CONVERT, conv_elapsed);
            crate::prof::add(
                crate::prof::FOBOS_COPY,
                ingest_elapsed.saturating_sub(conv_elapsed),
            );
            if iq.is_empty() {
                return Err("Fobos stream empty".into());
            }
            let want_cu8 = bg.want_iq_cu8.load(Ordering::SeqCst);
            let wideband = bg.wideband_iq.load(Ordering::SeqCst);
            let t_cu8 = Instant::now();
            let cu8 = if want_cu8 { Some(iq_to_cu8(&iq)) } else { None };
            if want_cu8 {
                crate::prof::add(crate::prof::FOBOS_CU8, t_cu8.elapsed());
            }
            let t_demod = Instant::now();
            let (mut chunk, full_mode) = {
                let mut dsp = bg.dsp.lock().unwrap_or_else(|e| e.into_inner());
                let chunk = dsp.demod_iq_ref(&iq);
                (chunk, dsp.compute_mode == "full")
            };
            crate::prof::add(crate::prof::FOBOS_DEMOD, t_demod.elapsed());
            chunk.iq_cu8 = cu8;
            if wideband {
                // In spectrum/skip mode the full-rate demodulator does not
                // need the block anymore, so hand it to the wideband scanner
                // without copying.  In full mode keep a private copy, like
                // the Python original (`iq.copy()`).
                let raw = if full_mode {
                    Arc::new(iq.clone())
                } else {
                    Arc::new(iq)
                };
                chunk.raw_iq = Some(raw);
                chunk.raw_iq_scale = 1.0;
            }
            crate::prof::add(crate::prof::FOBOS_READ, t_read.elapsed());
            Ok(chunk)
        })
        .await
        .map_err(|e| e.to_string())?
    }

    async fn skip(&self) -> Result<(), String> {
        let inner = self.inner.clone();
        let _guard = inner.read_lock.lock().await;
        let shared = inner
            .current_shared()
            .ok_or_else(|| "Fobos device is not open".to_string())?;
        let chunk_bytes = inner.transfer_samples.load(Ordering::SeqCst) * 4;
        tokio::task::spawn_blocking(move || -> Result<(), String> {
            let items = take_chunk_items(&shared, chunk_bytes)?;
            release_items(&shared, &items);
            Ok(())
        })
        .await
        .map_err(|e| e.to_string())?
    }

    async fn drain(&self) -> Result<usize, String> {
        let inner = self.inner.clone();
        let _guard = inner.read_lock.lock().await;
        let shared = inner.current_shared();
        let bg = inner.clone();
        tokio::task::spawn_blocking(move || -> Result<usize, String> {
            let discarded = if let Some(shared) = shared {
                let (items, discarded) = {
                    let mut st = shared.state.lock().unwrap_or_else(|e| e.into_inner());
                    let items: Vec<(usize, usize)> = st.ready.drain(..).collect();
                    let discarded = st.ready_bytes;
                    st.ready_bytes = 0;
                    (items, discarded)
                };
                release_items(&shared, &items);
                discarded
            } else {
                0
            };
            bg.dsp
                .lock()
                .unwrap_or_else(|e| e.into_inner())
                .reset_iq_state();
            Ok(discarded)
        })
        .await
        .map_err(|e| e.to_string())?
    }

    async fn set_gain(&self, db: Option<f64>) -> bool {
        let inner = self.inner.clone();
        match db {
            None => *inner.gain_db.lock().unwrap_or_else(|e| e.into_inner()) = None,
            Some(v) => {
                if !v.is_finite() {
                    return false;
                }
                *inner.gain_db.lock().unwrap_or_else(|e| e.into_inner()) =
                    Some(v.clamp(0.0, 50.0));
            }
        }
        let now = *inner.gain_db.lock().unwrap_or_else(|e| e.into_inner());
        {
            let limits = inner.limits.lock().unwrap_or_else(|e| e.into_inner()).clone();
            *inner.gain_state.lock().unwrap_or_else(|e| e.into_inner()) =
                gain_codes(&limits, now);
        }
        inner
            .info
            .lock()
            .unwrap_or_else(|e| e.into_inner())
            .gain_db = now.map(round1);
        let stream = inner
            .usb
            .lock()
            .unwrap_or_else(|e| e.into_inner())
            .clone();
        if inner.opened.load(Ordering::SeqCst) {
            if let Some(stream) = stream {
                let bg = inner.clone();
                let _ =
                    tokio::task::spawn_blocking(move || apply_gain_sync(&bg, &stream)).await;
            }
        }
        inner
            .dsp
            .lock()
            .unwrap_or_else(|e| e.into_inner())
            .reset_filters();
        true
    }

    fn hardware_options(&self) -> Option<Value> {
        let limits = self
            .inner
            .limits
            .lock()
            .unwrap_or_else(|e| e.into_inner())
            .clone();
        let current = *self
            .inner
            .baseband_filter_hz
            .lock()
            .unwrap_or_else(|e| e.into_inner());
        Some(json!({
            "baseband_filter_hz": current,
            "baseband_filter_supported": true,
            "baseband_filter_choices": fobos_filter_choices(&limits, current),
        }))
    }

    async fn set_hardware_option(&self, key: &str, value: &Value) -> bool {
        if !key.trim().eq_ignore_ascii_case("baseband_filter_hz") {
            return false;
        }
        let is_auto = value.is_null()
            || value
                .as_str()
                .map(|s| matches!(s.trim().to_ascii_lowercase().as_str(), "" | "auto" | "0"))
                .unwrap_or(false)
            || value.as_f64().map(|v| v == 0.0).unwrap_or(false);
        let parsed: Option<u32> = if is_auto {
            None
        } else {
            match parse_option_i64(value, 100_000, 64_000_000) {
                Some(v) => Some(v as u32),
                None => return false,
            }
        };
        *self
            .inner
            .baseband_filter_hz
            .lock()
            .unwrap_or_else(|e| e.into_inner()) = parsed;
        if self.inner.opened.load(Ordering::SeqCst) {
            let stream = self
                .inner
                .usb
                .lock()
                .unwrap_or_else(|e| e.into_inner())
                .clone();
            if let Some(stream) = stream {
                let res = tokio::task::spawn_blocking(move || -> Result<(), String> {
                    if let Some(hz) = parsed {
                        stream.send_u64(CMD_SET_BANDWIDTH, hz as u64)
                    } else {
                        stream.send_u64(CMD_SET_AUTO_BANDWIDTH, (0.9 * 1024.0) as u64)
                    }
                })
                .await;
                if !matches!(res, Ok(Ok(()))) {
                    return false;
                }
            }
        }
        self.inner
            .dsp
            .lock()
            .unwrap_or_else(|e| e.into_inner())
            .reset_filters();
        true
    }

    fn gain_profile(&self) -> Option<GainProfile> {
        let limits = self
            .inner
            .limits
            .lock()
            .unwrap_or_else(|e| e.into_inner())
            .clone();
        let (code, vga) = *self.inner.gain_state.lock().unwrap_or_else(|e| e.into_inner());
        let lna_values: Vec<f64> = limits
            .lna_db
            .iter()
            .enumerate()
            .filter(|(i, _)| *i != 1)
            .map(|(_, v)| *v)
            .collect();
        let code_idx = (code.max(0) as usize).min(limits.lna_db.len().saturating_sub(1));
        Some(GainProfile {
            lna_db: limits.lna_db[code_idx],
            vga_db: (vga * 2) as f64,
            amp: false,
            lna_choices: lna_values,
            vga_min: 0.0,
            vga_max: (limits.vga_max_code * 2) as f64,
            vga_step: 2.0,
            vga_supported: true,
            amp_supported: false,
        })
    }

    async fn set_gain_profile(
        &self,
        lna_db: Option<f64>,
        vga_db: Option<f64>,
        amp: Option<bool>,
    ) -> bool {
        let _ = amp;
        let limits = self
            .inner
            .limits
            .lock()
            .unwrap_or_else(|e| e.into_inner())
            .clone();
        {
            let mut st = self.inner.gain_state.lock().unwrap_or_else(|e| e.into_inner());
            if let Some(value) = lna_db {
                if !value.is_finite() {
                    return false;
                }
                let mut best_code = 0i32;
                let mut best_diff = f64::INFINITY;
                for code in [0usize, 2, 3] {
                    if let Some(db) = limits.lna_db.get(code) {
                        let diff = (db - value).abs();
                        if diff < best_diff {
                            best_diff = diff;
                            best_code = code as i32;
                        }
                    }
                }
                st.0 = best_code;
            }
            if let Some(value) = vga_db {
                if !value.is_finite() {
                    return false;
                }
                let max_db = (limits.vga_max_code * 2) as f64;
                let code = (value.clamp(0.0, max_db) / 2.0).round_ties_even() as i32;
                st.1 = code.clamp(0, limits.vga_max_code);
            }
        }
        let (code, vga) = *self.inner.gain_state.lock().unwrap_or_else(|e| e.into_inner());
        let lna_val = limits
            .lna_db
            .get(code.max(0) as usize)
            .copied()
            .unwrap_or(0.0);
        let total = lna_val + (vga * 2) as f64;
        *self.inner.gain_db.lock().unwrap_or_else(|e| e.into_inner()) = Some(total);
        self.inner
            .info
            .lock()
            .unwrap_or_else(|e| e.into_inner())
            .gain_db = Some(round1(total));
        let stream = self
            .inner
            .usb
            .lock()
            .unwrap_or_else(|e| e.into_inner())
            .clone();
        if self.inner.opened.load(Ordering::SeqCst) {
            if let Some(stream) = stream {
                let bg = self.inner.clone();
                let _ = tokio::task::spawn_blocking(move || apply_gain_sync(&bg, &stream)).await;
            }
        }
        self.inner
            .dsp
            .lock()
            .unwrap_or_else(|e| e.into_inner())
            .reset_filters();
        true
    }

    async fn set_sample_rate(&self, hz: u32) -> bool {
        let inner = self.inner.clone();
        let limits = inner.limits.lock().unwrap_or_else(|e| e.into_inner()).clone();
        let target = normalize_rate(&limits, hz);
        if hz != target {
            return false;
        }
        let current = inner.dsp.lock().unwrap_or_else(|e| e.into_inner()).sample_rate;
        let info_rate = inner.info.lock().unwrap_or_else(|e| e.into_inner()).sample_rate;
        if target == current && info_rate == target as u64 {
            return true;
        }
        let opened = inner.opened.load(Ordering::SeqCst)
            && inner.usb.lock().unwrap_or_else(|e| e.into_inner()).is_some();
        if !opened {
            inner.apply_rate_metadata(target);
            let mut dsp = inner.dsp.lock().unwrap_or_else(|e| e.into_inner());
            dsp.reset_iq_state();
            dsp.clear_caches();
            return true;
        }

        let _guard = inner.read_lock.lock().await;
        let bg = inner.clone();
        let res: Result<(), String> = tokio::task::spawn_blocking(move || -> Result<(), String> {
            let stream = bg
                .usb
                .lock()
                .unwrap_or_else(|e| e.into_inner())
                .clone()
                .ok_or_else(|| "Fobos device is not open".to_string())?;
            stop_reader(&stream);
            let _ = stream.send_cmd_ignore(CMD_STOP, 0);
            bg.apply_rate_metadata(target);
            {
                let mut dsp = bg.dsp.lock().unwrap_or_else(|e| e.into_inner());
                dsp.reset_iq_state();
                dsp.reset_filters();
                dsp.clear_caches();
                dsp.deemph = 0.0;
            }
            stream.send_u64(CMD_SET_SAMPLE_RATE, target as u64)?;
            let filter = *bg
                .baseband_filter_hz
                .lock()
                .unwrap_or_else(|e| e.into_inner());
            if let Some(hz) = filter {
                stream.send_u64(CMD_SET_BANDWIDTH, hz as u64)?;
            }
            start_reader(&bg, &stream)
        })
        .await
        .map_err(|e| e.to_string())
        .and_then(|r| r);
        drop(_guard);
        if let Err(e) = res {
            eprintln!("[fobos] cannot set sample rate {target}: {e}");
            *inner.stream_fail.lock().unwrap_or_else(|e| e.into_inner()) =
                Some(format!("Fobos reconfiguration failed: {e}"));
            if let Some(shared) = inner.current_shared() {
                signal_stop(&shared);
            }
            return false;
        }
        true
    }

    fn set_offset(&self, hz: i64) -> bool {
        let mut dsp = self.inner.dsp.lock().unwrap_or_else(|e| e.into_inner());
        let limit = dsp.sample_rate as f64 * 0.47;
        let value = (hz as f64).clamp(-limit, limit);
        dsp.offset_hz = value.round() as i64;
        dsp.mix_phase = 0.0;
        dsp.iq_tail.clear();
        dsp.audio_tail.clear();
        dsp.base_tail.clear();
        dsp.decim_tail.clear();
        true
    }

    fn set_spectrum_bins(&self, bins: usize) {
        let mut dsp = self.inner.dsp.lock().unwrap_or_else(|e| e.into_inner());
        if (128..=4096).contains(&bins) && bins.is_power_of_two() && bins != dsp.bins {
            dsp.bins = bins;
            dsp.reset_filters();
        }
    }

    fn set_waterfall_config(&self, avg: Option<u32>, flatten: Option<bool>) {
        let mut dsp = self.inner.dsp.lock().unwrap_or_else(|e| e.into_inner());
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
        let mut dsp = self.inner.dsp.lock().unwrap_or_else(|e| e.into_inner());
        let text = fps.trim().to_lowercase();
        if text.is_empty()
            || text == "auto"
            || text == "0"
            || text == "none"
            || text == "off"
        {
            dsp.spectrum_emit_every = DEFAULT_SPECTRUM_EMIT_EVERY;
            dsp.spectrum_min_interval = 0.0;
            dsp.spectrum_chunk_index = 0;
            return;
        }
        let Ok(value) = text.replace(',', ".").parse::<f64>() else {
            return;
        };
        if !value.is_finite() || value <= 0.0 {
            return;
        }
        let value = value.clamp(1.0, 60.0);
        dsp.spectrum_min_interval = (1.0 / value - 0.006).max(0.010);
        dsp.spectrum_emit_every = 1;
        dsp.spectrum_chunk_index = 0;
    }

    fn set_channel_filter(&self, window: Option<&str>, order: Option<i64>, audio: Option<bool>) {
        let mut dsp = self.inner.dsp.lock().unwrap_or_else(|e| e.into_inner());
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
        }
    }

    fn set_bandwidth(&self, hz: Option<u32>) {
        let mut dsp = self.inner.dsp.lock().unwrap_or_else(|e| e.into_inner());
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

    fn set_iq_recording_enabled(&self, enabled: bool) {
        self.inner.want_iq_cu8.store(enabled, Ordering::SeqCst);
    }
}

// ---------------------------------------------------------------------------
// Tests (pure DSP / conversion / libusb loading; no hardware needed)
// ---------------------------------------------------------------------------
#[cfg(test)]
mod tests {
    use super::*;

    fn make_iq(n: usize, f_hz: f64, sr: f64, fm_hz: f64, dev_hz: f64, amp: f32) -> Vec<Complex32> {
        // Complex baseband tone, optionally FM-modulated around DC.
        let mut phase = 0.0f64;
        let mut out = Vec::with_capacity(n);
        for i in 0..n {
            let t = i as f64 / sr;
            let inst = if fm_hz > 0.0 {
                2.0 * PI * (f_hz * t + (dev_hz / fm_hz) * (2.0 * PI * fm_hz * t).sin())
            } else {
                2.0 * PI * f_hz * t
            };
            phase = inst;
            out.push(Complex32::new(amp * phase.cos() as f32, amp * phase.sin() as f32));
        }
        out
    }

    #[test]
    fn gain_mapping_matches_python() {
        let l = limits_for(3);
        assert_eq!(gain_codes(&l, None), (3, 8));
        assert_eq!(gain_codes(&l, Some(0.0)), (0, 0));
        assert_eq!(gain_codes(&l, Some(10.0)), (0, 5));
        assert_eq!(gain_codes(&l, Some(16.0)), (2, 0));
        assert_eq!(gain_codes(&l, Some(20.0)), (2, 2));
        assert_eq!(gain_codes(&l, Some(33.0)), (3, 0));
        // Python round(8.5) == 8 (banker's rounding) -> top point is 49 dB.
        assert_eq!(gain_codes(&l, Some(50.0)), (3, 8));
        assert_eq!(gain_codes(&l, Some(60.0)), (3, 8));
    }

    #[test]
    fn rate_normalization_matches_python() {
        let l3 = limits_for(3);
        assert_eq!(normalize_rate(&l3, 8_000_000), 8_000_000);
        assert_eq!(normalize_rate(&l3, 9_000_000), 8_000_000);
        assert_eq!(normalize_rate(&l3, 9_400_000), 10_000_000);
        assert_eq!(normalize_rate(&l3, 20_000_000), 20_000_000);
        assert_eq!(normalize_rate(&l3, 64_000_000), 50_000_000);
        assert_eq!(normalize_rate(&l3, 1_000_000), 8_000_000);
        let l4 = limits_for(4);
        assert_eq!(normalize_rate(&l4, 64_000_000), 64_000_000);
        assert_eq!(normalize_rate(&l4, 9_000_000), 9_000_000);
        assert_eq!(rate_sizes(8_000_000), (13 * 8192, 13 * 8192 * 4));
        assert_eq!(rate_sizes(50_000_000), (81 * 8192, 81 * 8192 * 4));
        assert_eq!(rate_sizes(64_000_000), (104 * 8192, 104 * 8192 * 4));
    }

    #[test]
    fn usb2_link_limits_rate_to_20msps() {
        assert!(usb_link_is_usb2(3, 0x0300)); // USB 3 device on a USB 2 port
        assert!(usb_link_is_usb2(1, 0x0200));
        assert!(!usb_link_is_usb2(4, 0x0300));
        assert!(usb_link_is_usb2(0, 0x0200));
        assert!(!usb_link_is_usb2(0, 0x0300));
        let mut l3 = limits_for(3);
        limit_limits_for_usb_link(&mut l3, 3, 0x0300);
        assert_eq!(l3.max_rate, 20_000_000);
        assert_eq!(normalize_rate(&l3, 50_000_000), 20_000_000);
        assert_eq!(normalize_rate(&l3, 16_000_000), 16_000_000);
        let mut l4 = limits_for(4);
        limit_limits_for_usb_link(&mut l4, 4, 0x0300);
        assert_eq!(l4.max_rate, 64_000_000);
        assert_eq!(normalize_rate(&l4, 64_000_000), 64_000_000);
        limit_limits_for_usb_link(&mut l4, 0, 0x0200);
        assert_eq!(l4.max_rate, 20_000_000);
        assert_eq!(normalize_rate(&l4, 50_000_000), 20_000_000);
    }

    #[test]
    fn parse_revision() {
        assert_eq!(parse_hw_major("3.0.0"), 3);
        assert_eq!(parse_hw_major("4.1"), 4);
        assert_eq!(parse_hw_major(""), 3);
        assert_eq!(parse_hw_major("rev 2"), 2);
    }

    fn pack_words(flag_iq: bool, order: bool, samples: &[(u16, u16)]) -> Vec<u8> {
        let mut raw = Vec::with_capacity(samples.len() * 4);
        let f = (if flag_iq { USB_FLAG_IQ } else { 0 }) | (if order { USB_FLAG_ORDER } else { 0 });
        for (i, &(wi, wq)) in samples.iter().enumerate() {
            if i == 0 {
                // The decoder reads flags from the AND of the first pair's words.
                raw.extend_from_slice(&(f | wi).to_le_bytes());
                raw.extend_from_slice(&(f | wq).to_le_bytes());
            } else {
                raw.extend_from_slice(&wi.to_le_bytes());
                raw.extend_from_slice(&wq.to_le_bytes());
            }
        }
        raw
    }

    #[test]
    fn raw_conversion_flags_and_dc_removal() {
        // FLAG_IQ set: word0 = I, word1 = Q.  The DC estimate is taken from
        // every 64th pair (like the Python converter): with a period-4 ramp
        // that subset is constant, so mean_i = 8000 and mean_q = 8300.
        let n = 64 * 128;
        let samples: Vec<(u16, u16)> = (0..n)
            .map(|i| (8000 + (i % 4) as u16, 8300 + (i % 4) as u16))
            .collect();
        let raw = pack_words(true, false, &samples);
        let iq = convert_items(&[raw], true);
        assert_eq!(iq.len(), n);
        for k in 0..8 {
            let exp = (k % 4) as f32 / 8192.0;
            assert!((iq[k].re - exp).abs() < 1e-6, "re[{k}] = {}", iq[k].re);
            assert!((iq[k].im - exp).abs() < 1e-6, "im[{k}] = {}", iq[k].im);
        }
        // Without FLAG_IQ in the first-pair AND, word0 is Q and word1 is I
        // (i_word = 1).  Putting the flag only on word0 leaves the AND clear.
        let mut raw3 = Vec::with_capacity(n * 4);
        for i in 0..n {
            let q = 8192u16 + 1000 + (i % 2) as u16;
            let iw = 8192u16 + 2000 + (i % 2) as u16;
            if i == 0 {
                raw3.extend_from_slice(&(q | USB_FLAG_IQ).to_le_bytes());
                raw3.extend_from_slice(&iw.to_le_bytes());
            } else {
                raw3.extend_from_slice(&q.to_le_bytes());
                raw3.extend_from_slice(&iw.to_le_bytes());
            }
        }
        let iq3 = convert_items(&[raw3], false);
        assert_eq!(iq3.len(), n);
        for k in 0..4 {
            let exp_i = (2000 + (k % 2) as i32) as f32 / 8192.0;
            let exp_q = (1000 + (k % 2) as i32) as f32 / 8192.0;
            assert!((iq3[k].re - exp_i).abs() < 1e-6, "swap re[{k}] = {}", iq3[k].re);
            assert!((iq3[k].im - exp_q).abs() < 1e-6, "swap im[{k}] = {}", iq3[k].im);
        }
    }

    #[test]
    fn raw_conversion_iq_swap_and_order() {
        // FLAG_IQ set: word0 = I, word1 = Q.  Check both columns decode as-is.
        let n = 2 * PACK_SAMPLES;
        let mut raw = Vec::with_capacity(n * 4);
        for i in 0..n {
            let iw = 8192u16 - 1000;
            let q = 8192u16 + 1000;
            if i == 0 {
                raw.extend_from_slice(&(iw | USB_FLAG_IQ).to_le_bytes());
                raw.extend_from_slice(&(q | USB_FLAG_IQ).to_le_bytes());
            } else {
                raw.extend_from_slice(&iw.to_le_bytes());
                raw.extend_from_slice(&q.to_le_bytes());
            }
        }
        let iq = convert_items(&[raw], false);
        assert_eq!(iq.len(), n);
        assert!((iq[10].re + 1000.0 / 8192.0).abs() < 1e-4, "re {}", iq[10].re);
        assert!((iq[10].im - 1000.0 / 8192.0).abs() < 1e-4, "im {}", iq[10].im);

        // ORDER flag: adjacent packs arrive swapped. Pack0 = A values, pack1 = B values.
        let mut raw = Vec::with_capacity(n * 4);
        for i in 0..n {
            let pack = i / PACK_SAMPLES;
            let val_i: u16 = if pack == 0 { 8192 + 111 } else { 8192 - 222 };
            let val_q: u16 = if pack == 0 { 8192 + 333 } else { 8192 - 444 };
            // Codes are 14-bit, so OR-ing the flags into the first pair is safe.
            if i == 0 {
                raw.extend_from_slice(&(val_i | USB_FLAG_IQ | USB_FLAG_ORDER).to_le_bytes());
                raw.extend_from_slice(&(val_q | USB_FLAG_IQ | USB_FLAG_ORDER).to_le_bytes());
            } else {
                raw.extend_from_slice(&val_i.to_le_bytes());
                raw.extend_from_slice(&val_q.to_le_bytes());
            }
        }
        let iq = convert_items(&[raw], false);
        assert_eq!(iq.len(), n);
        // Output starts with the source's second pack (B values).
        assert!((iq[0].re - (-222.0 / 8192.0)).abs() < 1e-4, "re0 {}", iq[0].re);
        assert!((iq[0].im - (-444.0 / 8192.0)).abs() < 1e-4, "im0 {}", iq[0].im);
        // After PACK_SAMPLES outputs we get the source's first pack (A values).
        let k = PACK_SAMPLES;
        assert!((iq[k].re - (111.0 / 8192.0)).abs() < 1e-4, "re1 {}", iq[k].re);
        assert!((iq[k].im - (333.0 / 8192.0)).abs() < 1e-4, "im1 {}", iq[k].im);
    }

    #[test]
    fn cu8_conversion() {
        let iq = vec![Complex32::new(0.0, 0.0), Complex32::new(1.0, -1.0), Complex32::new(-2.0, 0.5)];
        let c = iq_to_cu8(&iq);
        assert_eq!(c.len(), 6);
        assert_eq!(c[0], 127); // 0 -> 127.5 -> 127
        assert_eq!(c[1], 127);
        assert_eq!(c[2], 255);
        assert_eq!(c[3], 0);
        assert_eq!(c[4], 0);
        assert_eq!(c[5], 191); // 0.5*127.5+127.5 = 191.25 -> 191
    }

    #[test]
    fn dsp_wfm_at_demod_rate() {
        // 240 kS/s WFM: 1 kHz tone, 50 kHz deviation.
        let sr = 240_000.0;
        let iq = make_iq(240_000, 0.0, sr, 1_000.0, 50_000.0, 0.5);
        let mut dsp = Dsp::new(240_000);
        dsp.freq = 103_900_000;
        dsp.mode = "wfm".into();
        // First chunk: spectrum is due (chunk index 0), audio starts after filters.
        let chunk = dsp.demod_iq(iq);
        assert_eq!(chunk.pcm.len() % 2, 0);
        assert!(chunk.pcm.len() > 16000, "pcm len {}", chunk.pcm.len());
        let spec = chunk.spectrum.expect("spectrum");
        assert_eq!(spec.len(), 1024);
        assert_eq!(chunk.spectrum_bins, 1024);
        assert_eq!(chunk.spectrum_span_hz, sr);
        assert!(spec.iter().any(|&b| b > 64), "spectrum has signal");
        assert!(chunk.noise_db.is_some());
        assert!(chunk.psd_db.as_ref().map(|p| p.len()) == Some(1024));
        assert!(chunk.rssi.is_finite() && chunk.rssi < 0.0);
        // Audio should be a 1 kHz tone: non-zero, bounded.
        let peak = chunk.pcm.chunks_exact(2).map(|b| i16::from_le_bytes([b[0], b[1]]).abs()).max().unwrap_or(0);
        assert!(peak > 1000, "peak {peak}");
        // Second chunk (index 1) does not emit spectrum by default (every 5).
        let iq2 = make_iq(240_000, 0.0, sr, 1_000.0, 50_000.0, 0.5);
        let chunk2 = dsp.demod_iq(iq2);
        assert!(chunk2.spectrum.is_none());
        assert_eq!(chunk2.spectrum_bins, 0);
        assert!(chunk2.noise_db.is_some());
    }

    #[test]
    fn dsp_fobos_8msps_fast_decimation() {
        // 8 MS/s chunk = 13 * 8192 samples; WFM signal offset +30 kHz, 1 kHz tone.
        let sr = 8_000_000.0;
        let n = 13 * 8192;
        let mut dsp = Dsp::new(8_000_000);
        dsp.freq = 103_900_000;
        dsp.mode = "wfm".into();
        let mut total_pcm = 0usize;
        let mut spec_frames = 0usize;
        for pass in 0..10 {
            let iq = make_iq(n, 30_000.0, sr, 1_000.0, 50_000.0, 0.3);
            let chunk = dsp.demod_iq(iq);
            total_pcm += chunk.pcm.len();
            if let Some(s) = &chunk.spectrum {
                if !s.is_empty() {
                    spec_frames += 1;
                    assert_eq!(s.len(), 1024);
                }
            }
            let _ = pass;
        }
        // ~13.3 ms per chunk -> ~213 audio samples per chunk at 16 kHz.
        assert!(total_pcm > 10 * 160, "total pcm bytes {total_pcm}");
        assert_eq!(spec_frames, 2, "10 chunks with emit_every=5 -> 2 frames");
        assert!(dsp.fast_stages.len() >= 1, "fast decimation stages used");
        // Noise/interference check: fast path should land on the 240k demod rate family.
        let (_, work_rate) = dsp.downconvert_decimate(&[]);
        assert!((200_000.0..=400_000.0).contains(&work_rate));
        // 8 MS/s -> ratio 25 = 320 kS/s, an exact 20x multiple of 16 kHz audio,
        // mirroring Python's choose_ratio (32 -> 250 kHz fails the exact-step test).
        assert_eq!(choose_ratio(sr), 25);
        assert!((work_rate - 320_000.0).abs() < 1e-6);
    }

    #[test]
    fn dsp_nfm_and_am_and_digital() {
        let sr = 240_000.0;
        let iq = make_iq(240_000, 0.0, sr, 1_000.0, 3_000.0, 0.5);
        let mut dsp = Dsp::new(240_000);
        dsp.mode = "nfm".into();
        let chunk = dsp.demod_iq(iq);
        assert!(chunk.pcm.len() > 16000, "nfm pcm {}", chunk.pcm.len());
        assert!(chunk.spectrum.is_some());

        let iq = make_iq(240_000, 0.0, sr, 1_000.0, 0.0, 0.5);
        let mut dsp = Dsp::new(240_000);
        dsp.mode = "am".into();
        // AM: carrier + 1 kHz sidebands -> (1 + 0.5 cos) * exp(j 0)
        let mut am: Vec<Complex32> = Vec::with_capacity(240_000);
        for i in 0..240_000usize {
            let t = i as f64 / sr;
            let env = 0.5 * (1.0 + 0.6 * (2.0 * PI * 1_000.0 * t).cos());
            am.push(Complex32::new(env as f32, 0.0));
        }
        let chunk = dsp.demod_iq(am);
        assert!(chunk.pcm.len() > 16000, "am pcm {}", chunk.pcm.len());
        let _ = iq;

        let iq = make_iq(240_000, 0.0, sr, 0.0, 0.0, 0.5);
        let mut dsp = Dsp::new(240_000);
        dsp.mode = "p25".into();
        let chunk = dsp.demod_iq(iq);
        assert!(chunk.digital_pcm.as_ref().map(|d| d.len() > 1000) == Some(true));
        assert_eq!(chunk.digital_mode.as_deref(), Some("p25"));
        assert!(chunk.pcm.is_empty());
    }

    /// Optional cross-check against the Python reference implementation.
    /// Set FOBOS_CROSS_DIR to a directory containing `{wfm,nfm}_raw_XX.bin`,
    /// `{wfm,nfm}_meta.json` and the reference outputs generated by
    /// `FobosDevice._convert_chunk_items` + `_demod_iq`; skipped otherwise.
    #[test]
    fn cross_check_python_reference() {
        let Ok(dir) = std::env::var("FOBOS_CROSS_DIR") else {
            return;
        };
        let dir = PathBuf::from(dir);
        for mode in ["wfm", "nfm"] {
            let meta: serde_json::Value = serde_json::from_str(
                &std::fs::read_to_string(dir.join(format!("{mode}_meta.json"))).unwrap(),
            )
            .unwrap();
            let sr = meta["sample_rate"].as_u64().unwrap() as u32;
            assert_eq!(sr, 8_000_000);
            let mut dsp = Dsp::new(sr);
            dsp.freq = if mode == "wfm" { 103_900_000 } else { 145_500_000 };
            dsp.mode = mode.to_string();
            let chunks = meta["chunks"].as_array().unwrap();
            let mut worst_pcm = 0i32;
            let mut worst_spec = 0i32;
            let mut worst_psd = 0f64;
            let mut worst_rssi = 0f64;
            let mut worst_noise = 0f64;
            for (ci, c) in chunks.iter().enumerate() {
                let raw = std::fs::read(dir.join(format!("{mode}_raw_{ci:02}.bin"))).unwrap();
                let iq = convert_items(&[raw], true);
                assert_eq!(iq.len() as u64, c["iq_len"].as_u64().unwrap());
                let chunk = dsp.demod_iq(iq);
                let exp_len = c["pcm_len"].as_u64().unwrap() as usize;
                assert_eq!(chunk.pcm.len(), exp_len, "{mode} chunk {ci} pcm len");
                let exp_pcm =
                    std::fs::read(dir.join(format!("{mode}_pcm_{ci:02}.bin"))).unwrap();
                assert_eq!(exp_pcm.len(), exp_len);
                let mut diffs_pcm: Vec<i32> = chunk
                    .pcm
                    .chunks_exact(2)
                    .zip(exp_pcm.chunks_exact(2))
                    .map(|(a, b)| {
                        (i16::from_le_bytes([a[0], a[1]]) as i32
                            - i16::from_le_bytes([b[0], b[1]]) as i32)
                            .abs()
                    })
                    .collect();
                diffs_pcm.sort_unstable();
                let max_d = *diffs_pcm.last().unwrap_or(&0);
                let p99 = diffs_pcm[(diffs_pcm.len() * 99 / 100).min(diffs_pcm.len().saturating_sub(1))];
                worst_pcm = worst_pcm.max(max_d);
                let exp_rssi = c["rssi"].as_f64().unwrap();
                let dr = (chunk.rssi - exp_rssi).abs();
                worst_rssi = worst_rssi.max(dr);
                let exp_noise = c["noise_db"].as_f64();
                match (chunk.noise_db, exp_noise) {
                    (Some(a), Some(b)) => {
                        let d = (a - b).abs();
                        worst_noise = worst_noise.max(d);
                        assert!(d < 1e-3, "{mode} {ci} noise diff {d} ({a} vs {b})");
                    }
                    (None, None) => {}
                    other => panic!("{mode} {ci} noise presence mismatch {other:?}"),
                }
                let exp_spec = c["spectrum"].as_bool().unwrap();
                assert_eq!(chunk.spectrum.is_some(), exp_spec, "{mode} {ci} spectrum presence");
                assert_eq!(chunk.spectrum_bins as u64, c["spectrum_bins"].as_u64().unwrap());
                assert_eq!(chunk.spectrum_span_hz, c["spectrum_span_hz"].as_f64().unwrap());
                if exp_spec {
                    let got = chunk.spectrum.as_ref().unwrap();
                    let exp = std::fs::read(dir.join(format!("{mode}_spec_{ci:02}.bin"))).unwrap();
                    assert_eq!(got.len(), exp.len());
                    let mut ms = 0i32;
                    for (a, b) in got.iter().zip(exp.iter()) {
                        ms = ms.max((*a as i32 - *b as i32).abs());
                    }
                    worst_spec = worst_spec.max(ms);
                    let exp_psd = std::fs::read(dir.join(format!("{mode}_psd_{ci:02}.bin"))).unwrap();
                    let got_psd = chunk.psd_db.as_ref().expect("psd_db");
                    assert_eq!(got_psd.len() * 4, exp_psd.len());
                    for (k, v) in got_psd.iter().enumerate() {
                        let e = f32::from_le_bytes([exp_psd[k * 4], exp_psd[k * 4 + 1], exp_psd[k * 4 + 2], exp_psd[k * 4 + 3]]);
                        worst_psd = worst_psd.max((*v as f64 - e as f64).abs());
                    }
                } else {
                    assert!(chunk.psd_db.is_none());
                }
                if ci < 2 {
                    eprintln!(
                        "[{mode} {ci}] pcm_len={} pcm max_diff={} p99={} rssi_diff={:.3e} noise={:?} spec_max_diff={}",
                        chunk.pcm.len(), max_d, p99, dr, chunk.noise_db, if exp_spec { worst_spec } else { 0 }
                    );
                }
            }
            eprintln!(
                "[{mode}] worst: pcm={worst_pcm} LSB, spec={worst_spec} units, psd={worst_psd:.4} dB, rssi={worst_rssi:.3e} dB, noise={worst_noise:.3e} dB"
            );
            assert!(worst_pcm <= 4, "pcm diff {worst_pcm}");
            assert!(worst_spec <= 2, "spectrum diff {worst_spec}");
            assert!(worst_psd < 0.01, "psd diff {worst_psd}");
            assert!(worst_rssi < 0.01, "rssi diff {worst_rssi}");
        }
    }

    #[test]
    fn libusb_loads_and_enumerates() {
        let lib = load_libusb().expect("libusb loadable");
        assert!(!lib.path.is_empty());
        assert!(lib.error_text(0).starts_with("LIBUSB_SUCCESS"));
        assert!(lib.error_text(-5).contains("NOT_FOUND") || lib.error_text(-5).contains("-5"));
        // Enumeration must never panic; on a machine without a Fobos it is empty.
        let devices = list_devices();
        for d in &devices {
            assert!(!d.product.is_empty());
            assert_eq!(d.agile, d.bcd == FOBOS_BCD_AGILE);
        }
        // Allocate a transfer through libusb and write our UsbTransfer layout into
        // it (sanity check of struct layout / allocator interop); then free it.
        let tptr = unsafe { (lib.alloc_transfer)(0) };
        assert!(!tptr.is_null());
        unsafe {
            let t = &mut *tptr;
            assert_eq!(t.callback.is_none(), true);
            assert_eq!(t.num_iso_packets, 0);
            t.endpoint = EP_BULK_IN;
            t.type_ = 2;
            t.timeout = 0;
            t.length = 1234;
            t.user_data = 7 as *mut c_void;
            t.callback = Some(transfer_cb);
            assert_eq!(t.length, 1234);
            assert_eq!(t.endpoint, 0x81);
            assert_eq!(t.user_data as usize, 7);
            assert!(t.callback.is_some());
        }
        // Allocate a second one to make sure the first write did not corrupt the heap.
        let tptr2 = unsafe { (lib.alloc_transfer)(0) };
        assert!(!tptr2.is_null());
        unsafe { (lib.free_transfer)(tptr) };
        unsafe { (lib.free_transfer)(tptr2) };
    }
}
