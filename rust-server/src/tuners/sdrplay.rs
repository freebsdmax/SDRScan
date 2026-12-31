// SPDX-License-Identifier: GPL-3.0-or-later
//! Native SDRplay RSP backend through the SDRplay API 3.x
//! (port of tuners/sdrplay.py, including the DSP inherited from tuners/rtltcp.py).
//!
//! The SDRplay API is loaded dynamically with `libloading`, so the same server
//! binary runs with or without the vendor DLL installed.  The native stream
//! callback copies 16-bit I/Q samples into a bounded per-receiver queue, which
//! is drained in ~68 ms blocks and demodulated by the pure-Rust DSP below
//! (polyphase decimation, channel/audio FIR, WFM/NFM/AM/SSB/digital
//! discriminators and the Welch panorama/PSD).
use super::base::{
    default_bandwidth, is_digital, now_ts, AudioChunk, SdrDevice, SPECTRUM_BINS, SPECTRUM_HI_DB,
    SPECTRUM_LO_DB,
};
use crate::analysis::percentile;
use crate::models::SdrInfo;
use async_trait::async_trait;
use libloading::Library;
use num_complex::Complex32;
use rustfft::FftPlanner;
use std::collections::{HashMap, HashSet};
use std::env;
use std::ffi::CStr;
use std::f64::consts::PI;
use std::os::raw::{c_int, c_short, c_uint, c_void};
use std::path::{Path, PathBuf};
use std::sync::atomic::{AtomicBool, AtomicU32, AtomicUsize, Ordering};
use std::sync::{Arc, Mutex, MutexGuard, OnceLock};
use std::time::{Duration, Instant};
use tokio::sync::Notify;

// ---------------------------------------------------------------------------
// SDRplay API constants (sdrplay_api.h / 3.x)
// ---------------------------------------------------------------------------
const SDRPLAY_MIN_RATE: u32 = 2_000_000;
const SDRPLAY_MAX_RATE: u32 = 3_200_000;
const SDRPLAY_FULL_SCALE: f32 = 32768.0;

// SDRplay API reason-for-update bits.
const UPDATE_DEV_FS: c_int = 0x0000_0001;
const UPDATE_TUNER_GR: c_int = 0x0000_8000;
const UPDATE_TUNER_FRF: c_int = 0x0002_0000;
const UPDATE_TUNER_BW_TYPE: c_int = 0x0004_0000;
const UPDATE_CTRL_AGC: c_int = 0x0100_0000;
#[allow(dead_code)]
const UPDATE_OVERLOAD_ACK: c_int = 0x0400_0000;

const TUNER_A: c_int = 1;

// sdrplay_api_Bw_MHzT
const BW_1_536: c_int = 1536;
const BW_5_000: c_int = 5000;

const IF_ZERO: c_int = 0;
const LO_AUTO: c_int = 1;
const AGC_50HZ: c_int = 2;
const AGC_SETPOINT_DBFS: c_int = -35;
const MIN_GR_NORMAL: c_int = 20;

// ---------------------------------------------------------------------------
// ctypes definitions matching the public SDRplay API 3.x headers.
// Field order/layout is identical to tuners/sdrplay.py and verified by the
// size/offset unit tests at the bottom of this file.
// ---------------------------------------------------------------------------
mod ffi {
    #![allow(dead_code)]
    use std::os::raw::{c_char, c_int, c_short, c_uint, c_void};

    #[repr(C)]
    #[derive(Clone, Copy)]
    pub struct DeviceT {
        pub ser_no: [u8; 64],
        pub hw_ver: u8,
        pub tuner: c_int,
        pub rsp_duo_mode: c_int,
        pub valid: u8,
        pub rsp_duo_sample_freq: f64,
        pub dev: *mut c_void,
    }

    #[repr(C)]
    #[derive(Clone, Copy)]
    pub struct FsFreqT {
        pub fs_hz: f64,
        pub sync_update: u8,
        pub re_cal: u8,
    }

    #[repr(C)]
    #[derive(Clone, Copy)]
    pub struct SyncUpdateT {
        pub sample_num: c_uint,
        pub period: c_uint,
    }

    #[repr(C)]
    #[derive(Clone, Copy)]
    pub struct ResetFlagsT {
        pub reset_gain_update: u8,
        pub reset_rf_update: u8,
        pub reset_fs_update: u8,
    }

    #[repr(C)]
    #[derive(Clone, Copy)]
    pub struct Rsp1aParamsT {
        pub rf_notch_enable: u8,
        pub rf_dab_notch_enable: u8,
    }

    #[repr(C)]
    #[derive(Clone, Copy)]
    pub struct Rsp2ParamsT {
        pub ext_ref_output_en: u8,
    }

    #[repr(C)]
    #[derive(Clone, Copy)]
    pub struct RspDuoParamsT {
        pub ext_ref_output_en: c_int,
    }

    #[repr(C)]
    #[derive(Clone, Copy)]
    pub struct RspDxParamsT {
        pub hdr_enable: u8,
        pub bias_t_enable: u8,
        pub antenna_sel: c_int,
        pub rf_notch_enable: u8,
        pub rf_dab_notch_enable: u8,
    }

    #[repr(C)]
    #[derive(Clone, Copy)]
    pub struct DevParamsT {
        pub ppm: f64,
        pub fs_freq: FsFreqT,
        pub sync_update: SyncUpdateT,
        pub reset_flags: ResetFlagsT,
        pub mode: c_int,
        pub samples_per_pkt: c_uint,
        pub rsp1a_params: Rsp1aParamsT,
        pub rsp2_params: Rsp2ParamsT,
        pub rsp_duo_params: RspDuoParamsT,
        pub rsp_dx_params: RspDxParamsT,
    }

    #[repr(C)]
    #[derive(Clone, Copy)]
    pub struct GainValuesT {
        pub curr: f32,
        pub max: f32,
        pub min: f32,
    }

    #[repr(C)]
    #[derive(Clone, Copy)]
    pub struct GainT {
        pub gr_db: c_int,
        pub lna_state: u8,
        pub sync_update: u8,
        pub min_gr: c_int,
        pub gain_vals: GainValuesT,
    }

    #[repr(C)]
    #[derive(Clone, Copy)]
    pub struct RfFreqT {
        pub rf_hz: f64,
        pub sync_update: u8,
    }

    #[repr(C)]
    #[derive(Clone, Copy)]
    pub struct DcOffsetTunerT {
        pub dc_cal: u8,
        pub speed_up: u8,
        pub track_time: c_int,
        pub refresh_rate_time: c_int,
    }

    #[repr(C)]
    #[derive(Clone, Copy)]
    pub struct TunerParamsT {
        pub bw_type: c_int,
        pub if_type: c_int,
        pub lo_mode: c_int,
        pub gain: GainT,
        pub rf_freq: RfFreqT,
        pub dc_offset_tuner: DcOffsetTunerT,
    }

    #[repr(C)]
    #[derive(Clone, Copy)]
    pub struct DcOffsetT {
        pub dc_enable: u8,
        pub iq_enable: u8,
    }

    #[repr(C)]
    #[derive(Clone, Copy)]
    pub struct DecimationT {
        pub enable: u8,
        pub decimation_factor: u8,
        pub wide_band_signal: u8,
    }

    #[repr(C)]
    #[derive(Clone, Copy)]
    pub struct AgcT {
        pub enable: c_int,
        pub set_point_dbfs: c_int,
        pub attack_ms: u16,
        pub decay_ms: u16,
        pub decay_delay_ms: u16,
        pub decay_threshold_db: u16,
        pub sync_update: c_int,
    }

    #[repr(C)]
    #[derive(Clone, Copy)]
    pub struct ControlParamsT {
        pub dc_offset: DcOffsetT,
        pub decimation: DecimationT,
        pub agc: AgcT,
        pub adsb_mode: c_int,
    }

    #[repr(C)]
    #[derive(Clone, Copy)]
    pub struct Rsp1aTunerParamsT {
        pub bias_t_enable: u8,
    }

    #[repr(C)]
    #[derive(Clone, Copy)]
    pub struct Rsp2TunerParamsT {
        pub bias_t_enable: u8,
        pub am_port_sel: c_int,
        pub antenna_sel: c_int,
        pub rf_notch_enable: u8,
    }

    #[repr(C)]
    #[derive(Clone, Copy)]
    pub struct RspDuoResetSlaveFlagsT {
        pub reset_gain_update: u8,
        pub reset_rf_update: u8,
    }

    #[repr(C)]
    #[derive(Clone, Copy)]
    pub struct RspDuoTunerParamsT {
        pub bias_t_enable: u8,
        pub tuner1_am_port_sel: c_int,
        pub tuner1_am_notch_enable: u8,
        pub rf_notch_enable: u8,
        pub rf_dab_notch_enable: u8,
        pub reset_slave_flags: RspDuoResetSlaveFlagsT,
    }

    #[repr(C)]
    #[derive(Clone, Copy)]
    pub struct RspDxTunerParamsT {
        pub hdr_bw: c_int,
    }

    #[repr(C)]
    #[derive(Clone, Copy)]
    pub struct RxChannelParamsT {
        pub tuner_params: TunerParamsT,
        pub ctrl_params: ControlParamsT,
        pub rsp1a_tuner_params: Rsp1aTunerParamsT,
        pub rsp2_tuner_params: Rsp2TunerParamsT,
        pub rsp_duo_tuner_params: RspDuoTunerParamsT,
        pub rsp_dx_tuner_params: RspDxTunerParamsT,
    }

    #[repr(C)]
    #[derive(Clone, Copy)]
    pub struct DeviceParamsT {
        pub dev_params: *mut DevParamsT,
        pub rx_channel_a: *mut RxChannelParamsT,
        pub rx_channel_b: *mut RxChannelParamsT,
    }

    #[repr(C)]
    #[derive(Clone, Copy)]
    pub struct StreamCbParamsT {
        pub first_sample_num: c_uint,
        pub gr_changed: c_int,
        pub rf_changed: c_int,
        pub fs_changed: c_int,
        pub num_samples: c_uint,
    }

    #[repr(C)]
    #[derive(Clone, Copy)]
    pub struct GainCbParamT {
        pub gr_db: c_uint,
        pub lna_grdb: c_uint,
        pub curr_gain: f64,
    }

    #[repr(C)]
    #[derive(Clone, Copy)]
    pub struct PowerOverloadCbParamT {
        pub power_overload_change_type: c_int,
    }

    #[repr(C)]
    #[derive(Clone, Copy)]
    pub struct RspDuoModeCbParamT {
        pub mode_change_type: c_int,
    }

    #[repr(C)]
    #[derive(Clone, Copy)]
    pub union EventParamsT {
        pub gain_params: GainCbParamT,
        pub power_overload_params: PowerOverloadCbParamT,
        pub rsp_duo_mode_params: RspDuoModeCbParamT,
    }

    pub type StreamCbFn = unsafe extern "C" fn(
        *mut c_short,
        *mut c_short,
        *mut StreamCbParamsT,
        c_uint,
        c_uint,
        *mut c_void,
    );
    pub type EventCbFn =
        unsafe extern "C" fn(c_int, c_int, *mut EventParamsT, *mut c_void);

    #[repr(C)]
    #[derive(Clone, Copy)]
    pub struct CallbackFnsT {
        pub stream_a_cb_fn: Option<StreamCbFn>,
        pub stream_b_cb_fn: Option<StreamCbFn>,
        pub event_cb_fn: Option<EventCbFn>,
    }

    // sdrplay_api_* function pointer types.
    pub type FnOpen = unsafe extern "C" fn() -> c_int;
    pub type FnClose = unsafe extern "C" fn() -> c_int;
    pub type FnApiVersion = unsafe extern "C" fn(*mut f32) -> c_int;
    pub type FnLockDeviceApi = unsafe extern "C" fn() -> c_int;
    pub type FnUnlockDeviceApi = unsafe extern "C" fn() -> c_int;
    pub type FnGetDevices =
        unsafe extern "C" fn(*mut DeviceT, *mut c_uint, c_uint) -> c_int;
    pub type FnSelectDevice = unsafe extern "C" fn(*mut DeviceT) -> c_int;
    pub type FnReleaseDevice = unsafe extern "C" fn(*mut DeviceT) -> c_int;
    pub type FnGetErrorString = unsafe extern "C" fn(c_int) -> *const c_char;
    pub type FnGetDeviceParams =
        unsafe extern "C" fn(*mut c_void, *mut *mut DeviceParamsT) -> c_int;
    pub type FnInit =
        unsafe extern "C" fn(*mut c_void, *mut CallbackFnsT, *mut c_void) -> c_int;
    pub type FnUninit = unsafe extern "C" fn(*mut c_void) -> c_int;
    pub type FnUpdate =
        unsafe extern "C" fn(*mut c_void, c_int, c_int, c_int) -> c_int;
}
use ffi::*;

// ---------------------------------------------------------------------------
// Library discovery and process-wide API handle
// ---------------------------------------------------------------------------

fn library_candidates() -> Vec<String> {
    let mut out: Vec<String> = Vec::new();
    let env_path = env::var("SDRSCAN_SDRPLAY_API")
        .ok()
        .filter(|s| !s.is_empty())
        .or_else(|| env::var("SDRPLAY_API").ok().filter(|s| !s.is_empty()));
    if let Some(p) = env_path {
        out.push(p);
    }
    if cfg!(windows) {
        let pf = env::var("ProgramFiles").unwrap_or_else(|_| r"C:\Program Files".to_string());
        let pf86 = env::var("ProgramFiles(x86)")
            .unwrap_or_else(|_| r"C:\Program Files (x86)".to_string());
        out.push(
            Path::new(&pf)
                .join("SDRplay")
                .join("API")
                .join("x64")
                .join("sdrplay_api.dll")
                .to_string_lossy()
                .into_owned(),
        );
        out.push(
            Path::new(&pf86)
                .join("SDRplay")
                .join("API")
                .join("x64")
                .join("sdrplay_api.dll")
                .to_string_lossy()
                .into_owned(),
        );
        // Bundled beside the server executable (if provided by an installer).
        let mut bases: Vec<PathBuf> = Vec::new();
        if let Ok(exe) = env::current_exe() {
            if let Some(dir) = exe.parent() {
                bases.push(dir.to_path_buf());
                if let Some(parent) = dir.parent() {
                    bases.push(parent.to_path_buf());
                }
            }
        }
        for base in bases {
            out.push(
                base.join("sdrplay")
                    .join("API")
                    .join("x64")
                    .join("sdrplay_api.dll")
                    .to_string_lossy()
                    .into_owned(),
            );
            out.push(
                base.join("API")
                    .join("x64")
                    .join("sdrplay_api.dll")
                    .to_string_lossy()
                    .into_owned(),
            );
            out.push(
                base.join("sdrplay_api.dll")
                    .to_string_lossy()
                    .into_owned(),
            );
        }
        out.push("sdrplay_api.dll".to_string());
    } else {
        out.push("libsdrplay_api.so".to_string());
        out.push("libsdrplay_api.so.3".to_string());
        out.push("/usr/local/lib/libsdrplay_api.so".to_string());
        out.push("/usr/local/lib/libsdrplay_api.so.3".to_string());
        out.push("/usr/lib/libsdrplay_api.so".to_string());
        out.push("/usr/lib/x86_64-linux-gnu/libsdrplay_api.so".to_string());
    }
    out
}

/// Locate and touch-load the SDRplay API shared library. Returns the first
/// candidate that the dynamic loader accepts, or `None` when the API is not
/// installed.
#[allow(dead_code)]
pub fn find_library() -> Option<String> {
    for candidate in library_candidates() {
        if candidate.is_empty() {
            continue;
        }
        let p = Path::new(&candidate);
        if p.is_absolute() && !p.exists() {
            continue;
        }
        // Touch-load to verify dependencies (service/driver may still be
        // absent, which is reported later by Open/GetDevices).
        if unsafe { Library::new(&candidate) }.is_ok() {
            return Some(candidate);
        }
    }
    None
}

/// True when the SDRplay API library can be loaded on this machine.
#[allow(dead_code)]
pub fn is_available() -> bool {
    find_library().is_some()
}

struct Api {
    _lib: Library,
    open: FnOpen,
    close: FnClose,
    api_version: FnApiVersion,
    lock_device_api: FnLockDeviceApi,
    unlock_device_api: FnUnlockDeviceApi,
    get_devices: FnGetDevices,
    select_device: FnSelectDevice,
    release_device: FnReleaseDevice,
    get_error_string: FnGetErrorString,
    get_device_params: FnGetDeviceParams,
    init: FnInit,
    uninit: FnUninit,
    update: FnUpdate,
}

impl Api {
    unsafe fn load(lib: Library, path: &str) -> Result<Self, String> {
        macro_rules! sym {
            ($name:literal, $ty:ty) => {{
                let s = lib
                    .get::<$ty>(concat!($name, "\0").as_bytes())
                    .map_err(|e| {
                        format!("SDRplay API symbol {} missing in {}: {}", $name, path, e)
                    })?;
                *s
            }};
        }
        let open: FnOpen = sym!("sdrplay_api_Open", FnOpen);
        let close: FnClose = sym!("sdrplay_api_Close", FnClose);
        let api_version: FnApiVersion = sym!("sdrplay_api_ApiVersion", FnApiVersion);
        let lock_device_api: FnLockDeviceApi =
            sym!("sdrplay_api_LockDeviceApi", FnLockDeviceApi);
        let unlock_device_api: FnUnlockDeviceApi =
            sym!("sdrplay_api_UnlockDeviceApi", FnUnlockDeviceApi);
        let get_devices: FnGetDevices = sym!("sdrplay_api_GetDevices", FnGetDevices);
        let select_device: FnSelectDevice =
            sym!("sdrplay_api_SelectDevice", FnSelectDevice);
        let release_device: FnReleaseDevice =
            sym!("sdrplay_api_ReleaseDevice", FnReleaseDevice);
        let get_error_string: FnGetErrorString =
            sym!("sdrplay_api_GetErrorString", FnGetErrorString);
        let get_device_params: FnGetDeviceParams =
            sym!("sdrplay_api_GetDeviceParams", FnGetDeviceParams);
        let init: FnInit = sym!("sdrplay_api_Init", FnInit);
        let uninit: FnUninit = sym!("sdrplay_api_Uninit", FnUninit);
        let update: FnUpdate = sym!("sdrplay_api_Update", FnUpdate);
        Ok(Self {
            _lib: lib,
            open,
            close,
            api_version,
            lock_device_api,
            unlock_device_api,
            get_devices,
            select_device,
            release_device,
            get_error_string,
            get_device_params,
            init,
            uninit,
            update,
        })
    }

    /// `sdrplay_api_GetErrorString` formatted like the Python backend:
    /// `"<text> (<code>)"` or `"SDRplay API error (<code>)"`.
    fn status(&self, code: c_int) -> String {
        unsafe {
            let p = (self.get_error_string)(code);
            if !p.is_null() {
                let text = CStr::from_ptr(p).to_string_lossy();
                if !text.is_empty() {
                    return format!("{} ({})", text, code);
                }
            }
        }
        format!("SDRplay API error ({})", code)
    }
}

struct GlobalApi {
    api: Arc<Api>,
    refs: usize,
}

struct ApiGlobal {
    inner: Option<GlobalApi>,
}

static API_STATE: OnceLock<Mutex<ApiGlobal>> = OnceLock::new();

fn api_state() -> &'static Mutex<ApiGlobal> {
    API_STATE.get_or_init(|| {
        Mutex::new(ApiGlobal {
            inner: None,
        })
    })
}

#[cfg(windows)]
static LAST_SERVICE_TRY: Mutex<f64> = Mutex::new(0.0);

#[cfg(windows)]
fn monotonic_secs() -> f64 {
    static START: OnceLock<Instant> = OnceLock::new();
    START.get_or_init(Instant::now).elapsed().as_secs_f64()
}

/// Best-effort restart of a stopped/crashed SDRplay Windows service.
#[cfg(windows)]
fn try_start_service() -> bool {
    use std::io::Read;
    use std::os::windows::process::CommandExt;
    use std::process::{Command, Stdio};

    const CREATE_NO_WINDOW: u32 = 0x0800_0000;

    let now = monotonic_secs();
    {
        let mut last = LAST_SERVICE_TRY.lock().unwrap_or_else(|e| e.into_inner());
        if now - *last < 15.0 {
            return false;
        }
        *last = now;
    }
    let mut cmd = Command::new("sc.exe");
    cmd.args(["start", "SDRplayAPIService"])
        .stdin(Stdio::null())
        .stdout(Stdio::piped())
        .stderr(Stdio::piped())
        .creation_flags(CREATE_NO_WINDOW);
    let mut child = match cmd.spawn() {
        Ok(c) => c,
        Err(e) => {
            eprintln!("[sdrplay] service start failed: {e}");
            return false;
        }
    };
    let deadline = Instant::now() + Duration::from_secs(6);
    let status = loop {
        match child.try_wait() {
            Ok(Some(s)) => break Some(s),
            Ok(None) => {
                if Instant::now() >= deadline {
                    let _ = child.kill();
                    let _ = child.wait();
                    break None;
                }
                std::thread::sleep(Duration::from_millis(50));
            }
            Err(e) => {
                eprintln!("[sdrplay] service start failed: {e}");
                return false;
            }
        }
    };
    let Some(status) = status else {
        return false;
    };
    let mut out = String::new();
    if let Some(mut so) = child.stdout.take() {
        let mut b = Vec::new();
        let _ = so.read_to_end(&mut b);
        out.push_str(&String::from_utf8_lossy(&b));
    }
    if let Some(mut se) = child.stderr.take() {
        let mut b = Vec::new();
        let _ = se.read_to_end(&mut b);
        out.push_str(&String::from_utf8_lossy(&b));
    }
    if status.code() == Some(0) {
        eprintln!("[sdrplay] started service SDRplayAPIService");
        std::thread::sleep(Duration::from_millis(800));
        return true;
    }
    let code = status.code().unwrap_or(-1);
    if code == 1056 || out.to_uppercase().contains("RUNNING") {
        return true;
    }
    let trimmed: String = out.trim().chars().take(200).collect();
    eprintln!("[sdrplay] service start failed ({code}): {trimmed}");
    false
}

#[cfg(not(windows))]
fn try_start_service() -> bool {
    false
}

/// Return a shared API library handle, opening the service if needed.
///
/// Process-wide handle: `sdrplay_api_Open`/`Close` are reference counted on
/// the service side; calling Close while another receiver in this process is
/// streaming (or spamming Open/Close from hot-plug polling) can destabilise
/// the SDRplay service.  All receivers and enumeration share one open handle.
fn api_acquire(path: Option<&str>) -> Result<Arc<Api>, String> {
    let resolved = match path {
        Some(p) if !p.is_empty() => p.to_string(),
        _ => find_library().ok_or_else(|| {
            "SDRplay API not installed (sdrplay_api.dll / libsdrplay_api.so not found)"
                .to_string()
        })?,
    };
    let mut st = api_state().lock().unwrap_or_else(|e| e.into_inner());
    if let Some(g) = st.inner.as_mut() {
        g.refs += 1;
        return Ok(g.api.clone());
    }
    let lib = unsafe { Library::new(&resolved) }
        .map_err(|e| format!("SDRplay API load {}: {}", resolved, e))?;
    let api = Arc::new(unsafe { Api::load(lib, &resolved)? });
    let mut code = unsafe { (api.open)() };
    if code != 0 && cfg!(windows) && try_start_service() {
        code = unsafe { (api.open)() };
    }
    if code != 0 {
        let msg = api.status(code);
        let hint = if cfg!(windows) {
            " — перевірте службу SDRplayAPIService (зупинена/впала?) або перевстановіть SDRplay API 3.15"
        } else {
            ""
        };
        return Err(format!("SDRplay API open: {}{}", msg, hint));
    }
    st.inner = Some(GlobalApi {
        api: api.clone(),
        refs: 1,
    });
    Ok(api)
}

/// Drop one reference; close the service only after the last receiver.
fn api_release(api: &Arc<Api>) {
    let mut st = api_state().lock().unwrap_or_else(|e| e.into_inner());
    let Some(g) = st.inner.as_mut() else {
        return;
    };
    if !Arc::ptr_eq(&g.api, api) {
        return;
    }
    g.refs = g.refs.saturating_sub(1);
    if g.refs == 0 {
        let _ = unsafe { (g.api.close)() };
        st.inner = None;
    }
}

fn ser_no_string(d: &DeviceT) -> String {
    let bytes: Vec<u8> = d
        .ser_no
        .iter()
        .take_while(|&&b| b != 0)
        .copied()
        .collect();
    String::from_utf8_lossy(&bytes).trim().to_string()
}

/// One detected SDRplay RSP receiver (`list_devices` item).
#[allow(dead_code)]
#[derive(Clone, Debug)]
pub struct SdrplayDeviceInfo {
    pub serial: String,
    pub hw_ver: i32,
    pub tuner: i32,
    pub index: usize,
}

/// Enumerate connected SDRplay RSP receivers through the API.
///
/// Returns an empty list when the API/service is not installed or no RSP is
/// connected, so automatic discovery can simply skip SDRplay.
pub fn list_devices() -> Vec<SdrplayDeviceInfo> {
    let mut out: Vec<SdrplayDeviceInfo> = Vec::new();
    let Ok(api) = api_acquire(None) else {
        return out;
    };
    let code = unsafe { (api.lock_device_api)() };
    if code != 0 {
        api_release(&api);
        return out;
    }
    {
        let mut devices: [DeviceT; 16] = unsafe { std::mem::zeroed() };
        let mut count: c_uint = 0;
        let code =
            unsafe { (api.get_devices)(devices.as_mut_ptr(), &mut count, 16) };
        if code == 0 {
            let mut seen: HashSet<String> = HashSet::new();
            let n = (count as usize).min(devices.len());
            for i in 0..n {
                let d = devices[i];
                if d.valid == 0 {
                    continue;
                }
                let serial = ser_no_string(&d);
                let key = if serial.is_empty() {
                    format!("#{i}")
                } else {
                    serial.clone()
                };
                if !seen.insert(key) {
                    continue;
                }
                out.push(SdrplayDeviceInfo {
                    serial,
                    hw_ver: d.hw_ver as i32,
                    tuner: d.tuner,
                    index: i,
                });
            }
        }
    }
    let _ = unsafe { (api.unlock_device_api)() };
    api_release(&api);
    out
}

// ---------------------------------------------------------------------------
// Native callback -> bounded ring-like queue
// ---------------------------------------------------------------------------

struct StreamInner {
    i: Vec<i16>,
    q: Vec<i16>,
    samples: usize,
    notified: bool,
    block_samples: usize,
    closing: bool,
    active: bool,
    failed: Option<String>,
}

struct StreamShared {
    inner: Mutex<StreamInner>,
    notify: Notify,
}

impl StreamShared {
    fn new(block_samples: usize) -> Self {
        Self {
            inner: Mutex::new(StreamInner {
                i: Vec::new(),
                q: Vec::new(),
                samples: 0,
                notified: false,
                block_samples: block_samples.max(1),
                closing: false,
                active: false,
                failed: None,
            }),
            notify: Notify::new(),
        }
    }

    fn lock(&self) -> MutexGuard<'_, StreamInner> {
        self.inner.lock().unwrap_or_else(|e| e.into_inner())
    }

    fn clear_buffers(g: &mut StreamInner) {
        g.i.clear();
        g.q.clear();
        g.samples = 0;
        g.notified = false;
    }

    fn prepare_open(&self, block_samples: usize) {
        let mut g = self.lock();
        Self::clear_buffers(&mut g);
        g.block_samples = block_samples.max(1);
        g.closing = false;
        g.failed = None;
    }

    /// Port of `SdrplayDevice._push_callback`: copies the interleaved 16-bit
    /// I/Q arrays into the queue, bounds it to ~12 blocks and wakes a waiter
    /// once a full block is available.
    fn push(&self, xi: *const i16, xq: *const i16, num_samples: usize, reset: bool) {
        if num_samples == 0 || xi.is_null() || xq.is_null() {
            return;
        }
        let mut wake = false;
        {
            let Ok(mut g) = self.inner.lock() else {
                return;
            };
            if g.closing {
                return;
            }
            if reset {
                Self::clear_buffers(&mut g);
            }
            let xs = unsafe { std::slice::from_raw_parts(xi, num_samples) };
            let xqs = unsafe { std::slice::from_raw_parts(xq, num_samples) };
            g.i.extend_from_slice(xs);
            g.q.extend_from_slice(xqs);
            g.samples += num_samples;
            // Bound the queue if nobody reads for a while: keep the newest few
            // blocks.
            let block = g.block_samples.max(1);
            let limit = block.saturating_mul(12);
            if g.samples > limit {
                let drop = g.samples.saturating_sub(block.saturating_mul(4));
                if drop > 0 {
                    let n_i = drop.min(g.i.len());
                    let n_q = drop.min(g.q.len());
                    g.i.drain(..n_i);
                    g.q.drain(..n_q);
                    g.samples = g.samples.saturating_sub(drop);
                }
            }
            if g.samples >= block && !g.notified {
                g.notified = true;
                wake = true;
            }
        }
        if wake {
            self.notify.notify_one();
        }
    }

    /// Port of `SdrplayDevice._on_event`.
    fn handle_event(&self, event_id: c_int) {
        match event_id {
            // 0 gain, 1 overload, 2 device removed, 3 RSPduo mode change,
            // 4 device failure.
            2 | 4 => {
                {
                    let Ok(mut g) = self.inner.lock() else {
                        return;
                    };
                    g.failed = Some(if event_id == 2 {
                        "SDRplay device disconnected".to_string()
                    } else {
                        "SDRplay device failure".to_string()
                    });
                }
                self.notify.notify_one();
            }
            1 => {
                eprintln!("[sdrplay] power overload notification");
            }
            _ => {}
        }
    }
}

unsafe extern "C" fn stream_a_callback(
    xi: *mut c_short,
    xq: *mut c_short,
    _params: *mut StreamCbParamsT,
    num_samples: c_uint,
    reset: c_uint,
    ctx: *mut c_void,
) {
    if ctx.is_null() {
        return;
    }
    let shared = &*(ctx as *const StreamShared);
    shared.push(xi, xq, num_samples as usize, reset != 0);
}

unsafe extern "C" fn stream_b_callback(
    _xi: *mut c_short,
    _xq: *mut c_short,
    _params: *mut StreamCbParamsT,
    _num_samples: c_uint,
    _reset: c_uint,
    _ctx: *mut c_void,
) {
    // RSPduo tuner B is not enabled by this single-tuner engine.
}

unsafe extern "C" fn event_callback(
    event_id: c_int,
    _tuner: c_int,
    _params: *mut EventParamsT,
    ctx: *mut c_void,
) {
    if ctx.is_null() {
        return;
    }
    let shared = &*(ctx as *const StreamShared);
    shared.handle_event(event_id);
}

// ---------------------------------------------------------------------------
// DSP helpers (adapted from tuners/rtltcp.py)
// ---------------------------------------------------------------------------
const OUT_SR: f64 = 16_000.0;
const DEMOD_SR: f64 = 240_000.0;
const WFM_DEVIATION: f64 = 75_000.0;
const DEEMPH_TAU: f64 = 50e-6;
const DECIM_TAPS_PER_PHASE: usize = 56;
const SPECTRUM_SEGMENTS: usize = 8;
const DISC_GAIN: f64 = 1.5;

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
        // 4-term Blackman-Harris (default, -92 dB sidelobes, SDR# BH4).
        _ => (0..n)
            .map(|k| {
                let xx = x(k);
                0.35875 - 0.48829 * xx.cos() + 0.14128 * (2.0 * xx).cos()
                    - 0.01168 * (3.0 * xx).cos()
            })
            .collect(),
    }
}

fn rolling_minmax(values: &[f64], window: usize, want_max: bool) -> Vec<f64> {
    let n = values.len();
    let pad = window / 2;
    let mut out = vec![0.0f64; n];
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

/// Smooth noise baseline under peaks: morphological opening (rolling min
/// followed by rolling max).  Stateless, so steady signals are never absorbed
/// into the noise profile.
fn flatten_baseline(db: &[f64]) -> Vec<f64> {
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

/// Welch-averaged, fftshift'ed power spectrum of up to 8 segments.
fn fftshift_psd(iq: &[Complex32], n: usize) -> Option<Vec<f64>> {
    if n == 0 || iq.len() < n {
        return None;
    }
    let segments = (iq.len() / n).min(SPECTRUM_SEGMENTS);
    if segments == 0 {
        return None;
    }
    let win = hanning(n);
    let cg: f64 = win.iter().sum::<f64>() / n as f64;
    let mut planner = FftPlanner::<f32>::new();
    let fft = planner.plan_fft_forward(n);
    let mut psd = vec![0.0f64; n];
    let mut buf = vec![Complex32::new(0.0, 0.0); n];
    let scale = (n as f64) * cg;
    for seg in 0..segments {
        let data = &iq[seg * n..(seg + 1) * n];
        for k in 0..n {
            buf[k] = data[k] * win[k] as f32;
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
    Some(psd)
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

/// Mix the software VFO offset to DC: out[i] = iq[i] * exp(j*(phase + delta*i)).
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

/// Valid-mode complex FIR convolution with a stateful `order - 1` sample tail.
/// `taps_rev` is the time-reversed tap vector, so output n is
/// `sum_k buf[n + k] * taps_rev[k]`.
fn fir_complex_valid(
    tail: &mut Vec<Complex32>,
    taps_rev: &[f32],
    input: &[Complex32],
) -> Vec<Complex32> {
    let order = taps_rev.len();
    if input.is_empty() || order == 0 {
        return Vec::new();
    }
    if tail.len() != order - 1 {
        tail.clear();
        tail.resize(order - 1, Complex32::new(0.0, 0.0));
    }
    let mut buf = Vec::with_capacity(tail.len() + input.len());
    buf.extend_from_slice(tail);
    buf.extend_from_slice(input);
    let mut out = Vec::with_capacity(input.len());
    for n in 0..input.len() {
        let mut re = 0.0f32;
        let mut im = 0.0f32;
        let win = &buf[n..n + order];
        for (k, c) in taps_rev.iter().enumerate() {
            re += win[k].re * c;
            im += win[k].im * c;
        }
        out.push(Complex32::new(re, im));
    }
    let keep = order - 1;
    let start = buf.len() - keep;
    tail.clear();
    tail.extend_from_slice(&buf[start..]);
    out
}

/// Valid-mode real FIR convolution with a stateful `order - 1` sample tail.
fn fir_real_valid(tail: &mut Vec<f32>, taps_rev: &[f32], input: &[f32]) -> Vec<f32> {
    let order = taps_rev.len();
    if input.is_empty() || order == 0 {
        return Vec::new();
    }
    if tail.len() != order - 1 {
        tail.clear();
        tail.resize(order - 1, 0.0);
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
    let keep = order - 1;
    let start = buf.len() - keep;
    tail.clear();
    tail.extend_from_slice(&buf[start..]);
    out
}

struct Dsp {
    sample_rate: u32,
    freq: u64,
    mode: String,
    offset_hz: f64,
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
    last_spectrum_emit: Option<Instant>,
    spectrum_min_interval: f64,
    spectrum_emit_every: usize,
    spectrum_chunk_index: usize,
    last_noise_db: Option<f64>,
    compute_mode: String,
}

impl Dsp {
    fn new(sample_rate: u32) -> Self {
        Self {
            sample_rate,
            freq: 0,
            mode: "nfm".into(),
            offset_hz: 0.0,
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
            avg_psd: None,
            filter_cache: HashMap::new(),
            audio_cache: HashMap::new(),
            decim_phases: HashMap::new(),
            last_spectrum_emit: None,
            spectrum_min_interval: 0.0,
            spectrum_emit_every: 1,
            spectrum_chunk_index: 0,
            last_noise_db: None,
            compute_mode: "full".into(),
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

    /// Port of RtltcpDevice._reset_spectrum_filters.
    fn reset_filters(&mut self) {
        self.avg_psd = None;
    }

    fn reset_tails(&mut self) {
        self.iq_tail.clear();
        self.decim_tail.clear();
        self.base_tail.clear();
        self.audio_tail.clear();
        self.mix_phase = 0.0;
    }

    /// Port of SdrplayDevice._reset_stream_state (DSP part).
    fn reset_stream_state(&mut self) {
        self.iq_tail.clear();
        self.decim_tail.clear();
        self.mix_phase = 0.0;
        self.reset_filters();
    }

    fn filter_taps(&mut self, cutoff_hz: f64, rate: f64) -> Vec<f32> {
        let cutoff = cutoff_hz.max(500.0).min(rate * 0.45);
        let order = self.effective_order();
        let window = self.filter_window.clone();
        // Python's round() is round-half-to-even; use the same so cutoff
        // ties (e.g. 5625 Hz / 50 = 112.5) quantise to the same key.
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
        let mut taps: Vec<f64> = (0..n)
            .map(|i| {
                2.0 * fc
                    * sinc(2.0 * fc * (i as f64 - (n as f64 - 1.0) / 2.0))
                    * w[i]
            })
            .collect();
        let sum: f64 = taps.iter().sum();
        let div = sum.max(1e-12);
        for t in taps.iter_mut() {
            *t /= div;
        }
        let taps: Vec<f32> = taps.iter().map(|v| *v as f32).collect();
        if self.filter_cache.len() > 64 {
            self.filter_cache.clear();
        }
        self.filter_cache.insert(key, taps.clone());
        taps
    }

    fn audio_taps(&mut self, cutoff_hz: f64, rate: f64) -> Vec<f32> {
        let cutoff = cutoff_hz.max(300.0).min(rate * 0.45);
        let key = (
            (cutoff / 50.0).round_ties_even() as i64,
            rate.round_ties_even() as i64,
        );
        if let Some(t) = self.audio_cache.get(&key) {
            return t.clone();
        }
        let fc = key.0 as f64 * 50.0 / rate;
        let n = 1024usize;
        let w = window_values("blackman-harris-4", n);
        let mut taps: Vec<f64> = (0..n)
            .map(|i| {
                2.0 * fc
                    * sinc(2.0 * fc * (i as f64 - (n as f64 - 1.0) / 2.0))
                    * w[i]
            })
            .collect();
        let sum: f64 = taps.iter().sum();
        let div = sum.max(1e-12);
        for t in taps.iter_mut() {
            *t /= div;
        }
        let taps: Vec<f32> = taps.iter().map(|v| *v as f32).collect();
        if self.audio_cache.len() > 32 {
            self.audio_cache.clear();
        }
        self.audio_cache.insert(key, taps.clone());
        taps
    }

    /// Polyphase anti-alias decimator: dongle rate -> ~240 kS/s demod rate.
    fn decimate(&mut self, iq: Vec<Complex32>) -> (Vec<Complex32>, f64) {
        let sr = self.sample_rate as f64;
        let ratio = choose_ratio(sr);
        if ratio <= 1 {
            return (iq, sr);
        }
        let phases = self.decim_phases.entry(ratio).or_insert_with(|| {
            let cutoff = 105_000.0f64.min((sr / ratio as f64) * 0.45);
            let fc = cutoff / sr;
            let length = ratio * DECIM_TAPS_PER_PHASE;
            // Kaiser beta=9 with 56 taps/phase gives >95 dB stopband
            // attenuation from ~130 kHz while staying flat to 90 kHz.
            let w = kaiser(length, 9.0);
            let mut h: Vec<f64> = (0..length)
                .map(|i| {
                    2.0 * fc
                        * sinc(2.0 * fc * (i as f64 - (length as f64 - 1.0) / 2.0))
                        * w[i]
                })
                .collect();
            let sum: f64 = h.iter().sum();
            let div = if sum.abs() < 1e-12 { 1e-12 } else { sum };
            for v in h.iter_mut() {
                *v /= div;
            }
            (0..ratio)
                .map(|p| h[p..].iter().step_by(ratio).map(|v| *v as f32).collect())
                .collect()
        });
        let taps_per_phase = phases.iter().map(|p| p.len()).max().unwrap_or(0);
        let total_taps = ratio * taps_per_phase;
        let keep = total_taps.saturating_sub(1);
        if self.decim_tail.len() != keep {
            self.decim_tail.clear();
            self.decim_tail.resize(keep, Complex32::new(0.0, 0.0));
        }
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
                        re += buf[idx].re * *c;
                        im += buf[idx].im * *c;
                    }
                }
            }
            out.push(Complex32::new(re, im));
        }
        if keep > 0 {
            let start = buf.len() - keep;
            self.decim_tail.clear();
            self.decim_tail.extend_from_slice(&buf[start..]);
        } else {
            self.decim_tail.clear();
        }
        (out, sr / ratio as f64)
    }

    /// Apply the software VFO and decimate to the demodulator rate.
    fn downconvert_decimate(&mut self, mut iq: Vec<Complex32>) -> (Vec<Complex32>, f64) {
        let sr = self.sample_rate as f64;
        let offset = self.offset_hz;
        if offset != 0.0 {
            mix_iq(&mut iq, sr, offset, &mut self.mix_phase);
        }
        self.decimate(iq)
    }

    /// RF panorama (fftshift'ed, N bins), channel noise power (dBFS) and the
    /// unflattened per-bin PSD (dBFS) used by the multi-device stitcher.
    fn spectrum(&mut self, iq: &[Complex32]) -> (Vec<u8>, Option<f64>, Option<Vec<f32>>) {
        let n = self.bins;
        if n == 0 {
            return (Vec::new(), None, None);
        }
        let segments = (iq.len() / n).min(SPECTRUM_SEGMENTS);
        if segments < 1 {
            return (Vec::new(), None, None);
        }
        let Some(psd) = fftshift_psd(iq, n) else {
            return (Vec::new(), None, None);
        };
        let win = hanning(n);
        let cg: f64 = win.iter().sum::<f64>() / n as f64;

        // Robust noise-density estimate: a low percentile of the bins ignores
        // the signal itself and measures the noise floor.  The Welch PSD is
        // averaged over `segments` FFTs, so each bin follows a chi-square
        // distribution with df = 2*segments; correct the 3rd percentile up to
        // the mean with the Wilson-Hilferty quantile approximation.
        let p_low = percentile(&psd, 3.0);
        let noise_factor = win.iter().map(|w| w * w).sum::<f64>() / n as f64 / (cg * cg);
        let bandwidth = self.effective_bandwidth() as f64;
        let df = (2.0 * segments as f64).max(2.0);
        let z_low = -1.8807936081512509f64; // 3rd percentile of N(0,1)
        let base_q = 1.0 - 2.0 / (9.0 * df) + z_low * (2.0 / (9.0 * df)).sqrt();
        let q_low = df * base_q * base_q * base_q;
        let noise_mean_bin = p_low * (df / q_low.max(1e-9));
        let noise_power = noise_mean_bin * (bandwidth * n as f64 / self.sample_rate as f64)
            / noise_factor.max(1e-9);
        let noise_db = 10.0 * (noise_power + 1e-18).log10();

        // Display PSD: optional temporal averaging reduces noise speckle.
        let avg = self.wf_avg.max(1);
        let disp: Vec<f64> = if avg > 1 {
            let need_init = match &self.avg_psd {
                Some(a) => a.len() != n,
                None => true,
            };
            if need_init {
                self.avg_psd = Some(psd.clone());
                psd.clone()
            } else {
                let a = self.avg_psd.as_mut().unwrap();
                for (x, p) in a.iter_mut().zip(psd.iter()) {
                    *x += (*p - *x) / avg as f64;
                }
                a.clone()
            }
        } else {
            self.avg_psd = None;
            psd.clone()
        };
        let db: Vec<f64> = disp.iter().map(|p| 10.0 * (p + 1e-18).log10()).collect();
        let psd_db: Vec<f32> = db.iter().map(|v| *v as f32).collect();

        let rel: Vec<f64> = if self.wf_flatten {
            let base = flatten_baseline(&db);
            let mut r: Vec<f64> = db.iter().zip(base.iter()).map(|(a, b)| a - b).collect();
            let med = percentile(&r, 50.0);
            for v in r.iter_mut() {
                *v -= med;
            }
            r
        } else {
            let med = percentile(&db, 50.0);
            db.iter().map(|v| *v - med).collect()
        };
        let span = SPECTRUM_HI_DB - SPECTRUM_LO_DB;
        let pano: Vec<u8> = rel
            .iter()
            .map(|r| (((*r - SPECTRUM_LO_DB) / span) * 255.0).clamp(0.0, 255.0) as u8)
            .collect();
        (pano, Some(noise_db), Some(psd_db))
    }

    /// Port of RtltcpDevice._filter_iq: channel (IF) low-pass around the
    /// tuned frequency, stateful.
    fn filter_iq(&mut self, iq: Vec<Complex32>, rate: f64) -> Vec<Complex32> {
        let bandwidth = self.effective_bandwidth();
        let cutoff = bandwidth as f64 / 2.0;
        if cutoff >= rate * 0.44 {
            return iq;
        }
        let taps = self.filter_taps(cutoff, rate);
        let taps_rev: Vec<f32> = taps.iter().rev().copied().collect();
        fir_complex_valid(&mut self.iq_tail, &taps_rev, &iq)
    }

    /// Port of RtltcpDevice._filter_audio_lowpass: anti-alias/audio low-pass
    /// before decimation to the 16 kHz output.
    fn filter_audio_lowpass(&mut self, base: Vec<f32>, rate: f64) -> Vec<f32> {
        if !self.filter_audio || base.is_empty() {
            return base;
        }
        // Keep the pass-band inside the mode channel: WFM ~7.2 kHz (16 kHz
        // output Nyquist), NFM/AM narrower, voice modes >= 2.7 kHz.
        let cutoff = (self.effective_bandwidth() as f64 * 0.45).clamp(2700.0, 7200.0);
        let taps = self.audio_taps(cutoff, rate);
        let taps_rev: Vec<f32> = taps.iter().rev().copied().collect();
        fir_real_valid(&mut self.audio_tail, &taps_rev, &base)
    }

    /// Port of RtltcpDevice._demod_iq (excluding the optional native DSP lib).
    fn demod_iq(&mut self, iq: &[Complex32]) -> AudioChunk {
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
        let mut spectrum: Vec<u8> = Vec::new();
        let noise_db: Option<f64>;
        let mut psd_db: Option<Vec<f32>> = None;

        let interval = self.spectrum_emit_every.max(1);
        let mut spectrum_due = true;
        if interval > 1 {
            let idx = self.spectrum_chunk_index;
            spectrum_due = (idx % interval) == 0;
            self.spectrum_chunk_index = (idx + 1) % interval;
        }
        if spectrum_due && self.spectrum_min_interval > 0.0 {
            let now = Instant::now();
            match self.last_spectrum_emit {
                Some(last)
                    if now.duration_since(last).as_secs_f64() < self.spectrum_min_interval =>
                {
                    spectrum_due = false;
                }
                _ => {
                    self.last_spectrum_emit = Some(now);
                }
            }
        }
        if spectrum_due {
            let (pano, nd, pd) = self.spectrum(iq);
            spectrum = pano;
            noise_db = nd;
            psd_db = pd;
            self.last_noise_db = noise_db;
        } else {
            noise_db = self.last_noise_db;
        }

        if self.compute_mode == "spectrum" {
            let power = if iq.is_empty() {
                0.0
            } else {
                iq.iter()
                    .map(|c| (c.re * c.re + c.im * c.im) as f64)
                    .sum::<f64>()
                    / iq.len() as f64
            };
            let rssi = 10.0 * (power + 1e-12).log10();
            let bins = spectrum.len();
            return AudioChunk {
                pcm: Vec::new(),
                rssi,
                ts: now_ts(),
                spectrum: if spectrum.is_empty() {
                    None
                } else {
                    Some(spectrum)
                },
                spectrum_bins: bins,
                spectrum_span_hz: sr,
                noise_db,
                psd_db,
                psd_span_hz: sr,
                ..Default::default()
            };
        }

        // Software VFO + decimation.
        let (mut iq_dec, work_rate) = self.downconvert_decimate(iq.to_vec());
        let fresh_filter = self.iq_tail.is_empty();
        iq_dec = self.filter_iq(iq_dec, work_rate);
        if fresh_filter {
            self.base_tail.clear();
        }
        let power = if iq_dec.is_empty() {
            0.0
        } else {
            iq_dec
                .iter()
                .map(|c| (c.re * c.re + c.im * c.im) as f64)
                .sum::<f64>()
                / iq_dec.len() as f64
        };
        let rssi = 10.0 * (power + 1e-12).log10();
        let ts = now_ts();
        let bins = spectrum.len();

        if is_digital(&self.mode) {
            // Digital modes need the FM discriminator waveform, not voice.
            let disc = self.discriminator_pcm(&iq_dec, work_rate);
            return AudioChunk {
                pcm: Vec::new(),
                rssi,
                ts,
                spectrum: if spectrum.is_empty() {
                    None
                } else {
                    Some(spectrum)
                },
                spectrum_bins: bins,
                spectrum_span_hz: sr,
                noise_db,
                psd_db,
                psd_span_hz: sr,
                digital_pcm: Some(disc),
                digital_mode: Some(self.mode.clone()),
                ..Default::default()
            };
        }

        let n = iq_dec.len();
        let mut base: Vec<f32> = Vec::with_capacity(n.saturating_sub(1));
        match self.mode.as_str() {
            "wfm" => {
                // Wideband FM: instantaneous frequency, scaled to +-1 for
                // 75 kHz deviation.
                let scale = (work_rate / (2.0 * PI * WFM_DEVIATION)) as f32;
                for i in 0..n.saturating_sub(1) {
                    let d = iq_dec[i + 1] * iq_dec[i].conj();
                    base.push(d.im.atan2(d.re) * scale);
                }
            }
            "am" => {
                base.extend(iq_dec.iter().map(|c| c.norm()));
                if !base.is_empty() {
                    let mean = base.iter().sum::<f32>() / base.len() as f32;
                    for v in base.iter_mut() {
                        *v -= mean;
                    }
                }
            }
            _ => {
                // NFM / USB / LSB: FM discriminator, +-1 for +-pi/2 rad.
                let scale = 2.0f32 / std::f32::consts::PI;
                for i in 0..n.saturating_sub(1) {
                    let d = iq_dec[i + 1] * iq_dec[i].conj();
                    base.push(d.im.atan2(d.re) * scale);
                }
            }
        }

        let decim = ((work_rate / OUT_SR).round_ties_even() as usize).max(1);
        let filtered = self.filter_audio_lowpass(base, work_rate);
        let mut full = std::mem::take(&mut self.base_tail);
        full.extend_from_slice(&filtered);
        let out_n = full.len() / decim;
        self.base_tail = full[out_n * decim..].to_vec();
        if out_n == 0 {
            return AudioChunk {
                pcm: Vec::new(),
                rssi,
                ts,
                spectrum: if spectrum.is_empty() {
                    None
                } else {
                    Some(spectrum)
                },
                spectrum_bins: bins,
                spectrum_span_hz: sr,
                noise_db,
                psd_db,
                psd_span_hz: sr,
                ..Default::default()
            };
        }
        // The low-pass above already suppresses aliases; decimate by picking
        // one sample out of each group.
        let mut audio: Vec<f32> = Vec::with_capacity(out_n);
        for i in 0..out_n {
            audio.push(full[i * decim]);
        }
        let mean = audio.iter().sum::<f32>() / audio.len() as f32; // DC block
        for v in audio.iter_mut() {
            *v -= mean;
        }

        if self.mode == "wfm" {
            // Broadcast FM de-emphasis (50 us): one-pole low-pass, state kept
            // between blocks.
            let alpha = 1.0 - (-1.0 / (OUT_SR * DEEMPH_TAU)).exp();
            let mut state = self.deemph;
            for v in audio.iter_mut() {
                state += alpha * (*v as f64 - state);
                *v = ((state * 0.9).clamp(-1.0, 1.0)) as f32;
            }
            self.deemph = state;
        } else {
            for v in audio.iter_mut() {
                *v = (*v * 1.5).clamp(-1.0, 1.0); // soft limiter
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
            spectrum: if spectrum.is_empty() {
                None
            } else {
                Some(spectrum)
            },
            spectrum_bins: bins,
            spectrum_span_hz: sr,
            noise_db,
            psd_db,
            psd_span_hz: sr,
            ..Default::default()
        }
    }

    /// FM discriminator audio at 48 kHz PCM16LE (16 kHz base upsampled x3).
    /// Scaling keeps roughly +-3000 for DMR outer symbols and +-8100 for P25.
    fn discriminator_pcm(&self, iq: &[Complex32], work_rate: f64) -> Vec<u8> {
        let n = iq.len();
        let n16 = ((n as f64 * 16000.0 / work_rate).round_ties_even() as usize).max(1);
        if n < 2 {
            return vec![0u8; n16 * 6];
        }
        let mut inst: Vec<f32> = Vec::with_capacity(n - 1);
        for i in 0..n - 1 {
            let d = iq[i + 1] * iq[i].conj();
            inst.push(d.im.atan2(d.re));
        }
        let src_n = inst.len();
        if src_n < 1 {
            return vec![0u8; n16 * 6];
        }
        // Hz -> int16 units: f = inst * work_rate / (2*pi), scaled by 1.5.
        let freq_scale = work_rate / (2.0 * PI);
        let freqs: Vec<f64> = if src_n == n16 {
            inst.iter()
                .map(|v| *v as f64 * freq_scale * DISC_GAIN)
                .collect()
        } else {
            (0..n16)
                .map(|i| {
                    let pos = (i as f64 * (src_n as f64 / n16 as f64))
                        .min((src_n - 1) as f64);
                    let lo = pos.floor() as usize;
                    let hi = (lo + 1).min(src_n - 1);
                    let frac = pos - lo as f64;
                    let v = inst[lo] as f64 * (1.0 - frac) + inst[hi] as f64 * frac;
                    v * freq_scale * DISC_GAIN
                })
                .collect()
        };
        let n48 = n16 * 3;
        // 16 kHz -> 48 kHz with linear interpolation.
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

/// Convert one native 16-bit I/Q block into normalized complex IQ + cu8 bytes
/// and run the DSP.
fn process_block(
    dsp: &mut Dsp,
    ib: &[i16],
    qb: &[i16],
    wideband: bool,
) -> AudioChunk {
    let n = ib.len().min(qb.len());
    let mut iq: Vec<Complex32> = Vec::with_capacity(n);
    let mut raw: Vec<u8> = Vec::with_capacity(n * 2);
    for k in 0..n {
        let i = ib[k] as f32 / SDRPLAY_FULL_SCALE;
        let q = qb[k] as f32 / SDRPLAY_FULL_SCALE;
        iq.push(Complex32::new(i, q));
        // Live IQ recording keeps the existing cu8 format.
        let iu = (i * 127.5 + 127.5).clamp(0.0, 255.0) as u8;
        let qu = (q * 127.5 + 127.5).clamp(0.0, 255.0) as u8;
        raw.push(iu);
        raw.push(qu);
    }
    let raw_iq = if wideband {
        Some(Arc::new(iq.clone()))
    } else {
        None
    };
    let mut chunk = dsp.demod_iq(&iq);
    chunk.iq_cu8 = Some(raw);
    if let Some(r) = raw_iq {
        chunk.raw_iq = Some(r);
        chunk.raw_iq_scale = 1.0;
    }
    chunk
}

// ---------------------------------------------------------------------------
// SDRplay device
// ---------------------------------------------------------------------------

/// Wrapper making a raw API pointer storable inside the `Send + Sync` device.
struct SendPtr<T>(*mut T);
unsafe impl<T> Send for SendPtr<T> {}
unsafe impl<T> Sync for SendPtr<T> {}

/// Boxed C struct (`DeviceT` contains a raw pointer, so it is not `Send` by
/// itself).  The box is kept alive for as long as the API device selection is
/// valid and freed after `sdrplay_api_ReleaseDevice`.
struct SendBox<T>(Box<T>);
unsafe impl<T> Send for SendBox<T> {}
unsafe impl<T> Sync for SendBox<T> {}
impl<T> std::ops::Deref for SendBox<T> {
    type Target = T;
    fn deref(&self) -> &T {
        &self.0
    }
}
impl<T> std::ops::DerefMut for SendBox<T> {
    fn deref_mut(&mut self) -> &mut T {
        &mut self.0
    }
}

struct Session {
    api: Arc<Api>,
    handle: SendPtr<c_void>,
    selected: SendBox<DeviceT>,
    params: SendPtr<DeviceParamsT>,
    _fns: Box<CallbackFnsT>,
    _shared: Arc<StreamShared>,
}

fn calc_block_samples(rate: u32) -> usize {
    ((rate as f64 * 0.068).round_ties_even() as usize).max(16_384)
}

fn round1(v: f64) -> f64 {
    (v * 10.0).round_ties_even() / 10.0
}

/// 5 MHz IF bandwidth keeps the full panorama for 2.4-3.2 MS/s; the
/// 1.536 MHz filter is enough at lower rates and is the API default.
fn bw_for_rate(rate: u32) -> c_int {
    if rate >= 2_400_000 {
        BW_5_000
    } else {
        BW_1_536
    }
}

/// SDRplay RSP receiver using the native SDRplay API.
pub struct SdrplayDevice {
    info: Mutex<SdrInfo>,
    gain_db: Mutex<Option<f64>>,
    serial: String,
    ppm: f64,
    sample_rate: AtomicU32,
    block_samples: AtomicUsize,
    dsp: Arc<Mutex<Dsp>>,
    session: Mutex<Option<Session>>,
    initialised: AtomicBool,
    closing: AtomicBool,
    last_error: Mutex<String>,
    api_version: Mutex<String>,
    wideband_iq: AtomicBool,
    shared: Arc<StreamShared>,
}

impl SdrplayDevice {
    /// Create a receiver for an optional serial number (empty picks the first
    /// RSP found by the API on `open`).
    pub fn new(serial: &str, sample_rate: u32, ppm: f64) -> Self {
        let serial_trimmed = serial.trim();
        let initial_id = if serial_trimmed.is_empty() {
            "sdrplay0".to_string()
        } else {
            format!("sdrplay-{}", serial_trimmed)
        };
        Self::new_with_options(&initial_id, serial, sample_rate, None, ppm)
    }

    /// Full constructor mirroring the Python signature
    /// `(dev_id, sample_rate, gain, serial, ppm)`.
    pub fn new_with_options(
        dev_id: &str,
        serial: &str,
        sample_rate: u32,
        gain: Option<f64>,
        ppm: f64,
    ) -> Self {
        let rate_raw = if sample_rate == 0 {
            2_400_000
        } else {
            sample_rate
        };
        let rate = rate_raw.clamp(SDRPLAY_MIN_RATE, SDRPLAY_MAX_RATE);
        let gain_value = gain.filter(|g| g.is_finite());
        let info = SdrInfo {
            id: dev_id.to_string(),
            name: "SDRplay RSP".into(),
            driver: "sdrplay".into(),
            min_freq: 10_000,
            max_freq: 2_000_000_000,
            sample_rate: rate as u64,
            connected: false,
            tuner: "SDRplay RSP".into(),
            max_sample_rate: SDRPLAY_MAX_RATE as u64,
            gain_db: gain_value.map(round1),
        };
        let block = calc_block_samples(rate);
        Self {
            info: Mutex::new(info),
            gain_db: Mutex::new(gain_value),
            serial: serial.trim().to_string(),
            ppm: if ppm.is_finite() { ppm } else { 0.0 },
            sample_rate: AtomicU32::new(rate),
            block_samples: AtomicUsize::new(block),
            dsp: Arc::new(Mutex::new(Dsp::new(rate))),
            session: Mutex::new(None),
            initialised: AtomicBool::new(false),
            closing: AtomicBool::new(false),
            last_error: Mutex::new(String::new()),
            api_version: Mutex::new(String::new()),
            wideband_iq: AtomicBool::new(false),
            shared: Arc::new(StreamShared::new(block)),
        }
    }

    /// Let the wideband scanner reuse this receiver's normalized IQ.
    #[allow(dead_code)]
    pub fn set_wideband_iq_enabled(&self, enabled: bool) {
        self.wideband_iq.store(enabled, Ordering::SeqCst);
    }

    #[allow(dead_code)]
    pub fn is_wideband_iq_enabled(&self) -> bool {
        self.wideband_iq.load(Ordering::SeqCst)
    }

    /// Port of RtltcpDevice.set_compute_mode: "full" (audio + spectrum),
    /// "spectrum" (spectrum/PSD only) or "skip" (no DSP at all).
    #[allow(dead_code)]
    pub fn set_compute_mode(&self, mode: &str) {
        let value = {
            let m = mode.trim().to_lowercase();
            if m == "spectrum" || m == "skip" {
                m
            } else {
                "full".to_string()
            }
        };
        let mut dsp = self.dsp.lock().unwrap_or_else(|e| e.into_inner());
        if dsp.compute_mode == value {
            return;
        }
        dsp.compute_mode = value.clone();
        if value == "full" {
            dsp.iq_tail.clear();
            dsp.decim_tail.clear();
            dsp.base_tail.clear();
            dsp.audio_tail.clear();
            dsp.mix_phase = 0.0;
        }
    }

    #[allow(dead_code)]
    pub fn api_version(&self) -> String {
        self.api_version.lock().unwrap_or_else(|e| e.into_inner()).clone()
    }

    /// Port of SdrplayDevice._gain_fields: auto AGC (-35 dBFS setpoint) or
    /// client gain 0..50 dB mapped to SDRplay gain reduction 59..20 dB.
    fn apply_gain_fields(&self, params: *mut DeviceParamsT) {
        if params.is_null() {
            return;
        }
        let gain_db = *self.gain_db.lock().unwrap_or_else(|e| e.into_inner());
        unsafe {
            let rx = (*params).rx_channel_a;
            if rx.is_null() {
                return;
            }
            let rx = &mut *rx;
            let gain = &mut rx.tuner_params.gain;
            match gain_db {
                None => {
                    rx.ctrl_params.agc.enable = AGC_50HZ;
                    rx.ctrl_params.agc.set_point_dbfs = AGC_SETPOINT_DBFS;
                    gain.gr_db = 40;
                    gain.lna_state = 0;
                    gain.min_gr = MIN_GR_NORMAL;
                }
                Some(g) => {
                    let level = g.clamp(0.0, 50.0);
                    gain.gr_db = (59.0 - level * 39.0 / 50.0).round_ties_even() as c_int;
                    gain.lna_state = 0;
                    gain.min_gr = MIN_GR_NORMAL;
                    rx.ctrl_params.agc.enable = 0;
                    rx.ctrl_params.agc.set_point_dbfs = AGC_SETPOINT_DBFS;
                }
            }
            gain.sync_update = 0;
        }
    }

    /// Port of SdrplayDevice._update.
    fn update(&self, reason: c_int, strict: bool) -> Result<bool, String> {
        if !self.initialised.load(Ordering::SeqCst) {
            return Ok(true);
        }
        let guard = self.session.lock().unwrap_or_else(|e| e.into_inner());
        let Some(sess) = guard.as_ref() else {
            return Ok(true);
        };
        let code = unsafe { (sess.api.update)(sess.handle.0, TUNER_A, reason, 0) };
        if code != 0 {
            let msg = sess.api.status(code);
            eprintln!("[sdrplay] update 0x{:x} failed: {}", reason, msg);
            if strict {
                return Err(format!("SDRplay update: {}", msg));
            }
            return Ok(false);
        }
        Ok(true)
    }

    fn lock_shared(&self) -> MutexGuard<'_, StreamInner> {
        self.shared.lock()
    }

    /// Port of SdrplayDevice._reset_stream_state.
    fn reset_stream_state(&self) {
        {
            let mut dsp = self.dsp.lock().unwrap_or_else(|e| e.into_inner());
            dsp.reset_stream_state();
        }
        let mut g = self.lock_shared();
        StreamShared::clear_buffers(&mut g);
    }

    /// Port of SdrplayDevice._take_iq_block: wait for one full block of 16-bit
    /// I/Q samples from the native callback queue.
    async fn take_iq_block(&self) -> Result<(Vec<i16>, Vec<i16>), String> {
        loop {
            let got: Option<(Vec<i16>, Vec<i16>)> = {
                let mut g = self.lock_shared();
                if let Some(f) = &g.failed {
                    return Err(f.clone());
                }
                if !g.active {
                    return Err("SDRplay device is not open".to_string());
                }
                let block = g.block_samples.max(1);
                if g.samples >= block {
                    let i: Vec<i16> = g.i.drain(..block).collect();
                    let q: Vec<i16> = g.q.drain(..block).collect();
                    g.samples -= block;
                    g.notified = g.samples >= block;
                    Some((i, q))
                } else {
                    g.notified = false;
                    None
                }
            };
            if let Some(pair) = got {
                // The API callback thread can keep the buffer non-empty; yield
                // after each block so a tight read()/skip() loop can never
                // starve the runtime.
                tokio::task::yield_now().await;
                return Ok(pair);
            }
            match tokio::time::timeout(Duration::from_secs(1), self.shared.notify.notified()).await
            {
                Ok(()) => continue,
                Err(_) => {
                    let g = self.lock_shared();
                    if let Some(f) = &g.failed {
                        return Err(f.clone());
                    }
                    return Err("SDRplay stream timeout".to_string());
                }
            }
        }
    }

    fn open_sync(&self) -> Result<(), String> {
        if self.initialised.load(Ordering::SeqCst)
            && self.session.lock().unwrap_or_else(|e| e.into_inner()).is_some()
        {
            return Ok(());
        }
        self.closing.store(false, Ordering::SeqCst);
        let block = calc_block_samples(self.sample_rate.load(Ordering::SeqCst));
        self.block_samples.store(block, Ordering::SeqCst);
        self.shared.prepare_open(block);

        let path = find_library().ok_or_else(|| {
            "SDRplay API not installed (sdrplay_api.dll / libsdrplay_api.so not found)"
                .to_string()
        })?;
        let api = api_acquire(Some(&path))?;

        let mut selected: Option<Box<DeviceT>> = None;
        let mut handle: *mut c_void = std::ptr::null_mut();

        let result: Result<Session, String> = (|| {
            let mut ver: f32 = 0.0;
            if unsafe { (api.api_version)(&mut ver) } == 0 {
                *self.api_version.lock().unwrap_or_else(|e| e.into_inner()) =
                    format!("{:.2}", ver);
            }
            let code = unsafe { (api.lock_device_api)() };
            if code != 0 {
                return Err(format!("SDRplay lock: {}", api.status(code)));
            }
            let sel_res: Result<Box<DeviceT>, String> = (|| {
                let mut devices: [DeviceT; 16] = unsafe { std::mem::zeroed() };
                let mut count: c_uint = 0;
                let code = unsafe {
                    (api.get_devices)(devices.as_mut_ptr(), &mut count, 16)
                };
                if code != 0 {
                    return Err(format!("SDRplay enumerate: {}", api.status(code)));
                }
                let mut chosen: Option<DeviceT> = None;
                let n = (count as usize).min(devices.len());
                for i in 0..n {
                    let d = devices[i];
                    if d.valid == 0 {
                        continue;
                    }
                    let serial = ser_no_string(&d);
                    if !self.serial.is_empty()
                        && serial.to_lowercase() != self.serial.to_lowercase()
                    {
                        continue;
                    }
                    chosen = Some(d);
                    break;
                }
                let Some(c) = chosen else {
                    if !self.serial.is_empty() {
                        return Err(format!(
                            "SDRplay RSP with serial '{}' not found",
                            self.serial
                        ));
                    }
                    return Err("No SDRplay RSP device found".to_string());
                };
                // RSPduo: choose single-tuner mode when available. Non-duo
                // devices report rspDuoMode=0 and are left untouched.
                let mut sel = Box::new(c);
                if sel.rsp_duo_mode != 0 && (sel.rsp_duo_mode & 1) != 0 {
                    sel.rsp_duo_mode = 1;
                }
                let code = unsafe { (api.select_device)(&mut *sel) };
                if code != 0 {
                    return Err(format!("SDRplay select: {}", api.status(code)));
                }
                Ok(sel)
            })();
            let _ = unsafe { (api.unlock_device_api)() };
            selected = Some(sel_res?);
            let mut params: *mut DeviceParamsT = std::ptr::null_mut();
            {
                let sel = selected.as_mut().unwrap();
                handle = sel.dev;
                if handle.is_null() {
                    return Err("SDRplay SelectDevice returned no handle".to_string());
                }
                let code = unsafe {
                    (api.get_device_params)(handle, &mut params as *mut *mut DeviceParamsT)
                };
                if code != 0 || params.is_null() {
                    return Err(format!("SDRplay device params: {}", api.status(code)));
                }
                if unsafe {
                    (*params).dev_params.is_null() || (*params).rx_channel_a.is_null()
                } {
                    return Err("SDRplay device parameters are incomplete".to_string());
                }
                let sr = self.sample_rate.load(Ordering::SeqCst);
                unsafe {
                    let dp = &mut *(*params).dev_params;
                    dp.fs_freq.fs_hz = sr as f64;
                    dp.ppm = self.ppm;
                    sel.rsp_duo_sample_freq = sr as f64;
                    let rx = &mut *(*params).rx_channel_a;
                    rx.tuner_params.bw_type = bw_for_rate(sr);
                    rx.tuner_params.if_type = IF_ZERO;
                    rx.tuner_params.lo_mode = LO_AUTO;
                    let current_freq = self
                        .dsp
                        .lock()
                        .unwrap_or_else(|e| e.into_inner())
                        .freq;
                    rx.tuner_params.rf_freq.rf_hz = if current_freq != 0 {
                        current_freq as f64
                    } else {
                        100_000_000.0
                    };
                }
            }
            self.apply_gain_fields(params);

            let mut fns = Box::new(CallbackFnsT {
                stream_a_cb_fn: Some(stream_a_callback),
                stream_b_cb_fn: Some(stream_b_callback),
                event_cb_fn: Some(event_callback),
            });
            let shared = self.shared.clone();
            let ctx = Arc::as_ptr(&shared) as *mut c_void;
            let code = unsafe {
                (api.init)(handle, &mut *fns as *mut CallbackFnsT, ctx)
            };
            if code != 0 {
                return Err(format!("SDRplay init: {}", api.status(code)));
            }
            let selected = selected.take().unwrap();
            Ok(Session {
                api: api.clone(),
                handle: SendPtr(handle),
                selected: SendBox(selected),
                params: SendPtr(params),
                _fns: fns,
                _shared: shared,
            })
        })();

        let session = match result {
            Ok(s) => s,
            Err(e) => {
                // Port of SdrplayDevice._cleanup_after_failed_open.
                self.closing.store(true, Ordering::SeqCst);
                if !handle.is_null() {
                    let _ = unsafe { (api.uninit)(handle) };
                }
                if let Some(sel) = selected.as_mut() {
                    let _ = unsafe { (api.release_device)(&mut **sel) };
                }
                api_release(&api);
                {
                    let mut g = self.lock_shared();
                    g.active = false;
                    StreamShared::clear_buffers(&mut g);
                    g.closing = false;
                }
                self.closing.store(false, Ordering::SeqCst);
                return Err(e);
            }
        };

        let serial = ser_no_string(&session.selected);
        let sr = self.sample_rate.load(Ordering::SeqCst);
        let gain_db = *self.gain_db.lock().unwrap_or_else(|e| e.into_inner());
        let info_snapshot = {
            let mut info = self.info.lock().unwrap_or_else(|e| e.into_inner());
            info.name = format!("SDRplay RSP {}", serial).trim().to_string();
            if !serial.is_empty() {
                // Upgrade a generic/placeholder id once the real serial is
                // known (also lets hot-plug detection avoid duplicates).
                info.id = format!("sdrplay-{}", serial);
            }
            info.sample_rate = sr as u64;
            info.max_sample_rate = SDRPLAY_MAX_RATE as u64;
            info.gain_db = gain_db.map(round1);
            info.connected = true;
            info.clone()
        };
        {
            let mut g = self.lock_shared();
            StreamShared::clear_buffers(&mut g);
            g.failed = None;
            g.closing = false;
            g.block_samples = calc_block_samples(sr).max(1);
            g.active = true;
        }
        *self.session.lock().unwrap_or_else(|e| e.into_inner()) = Some(session);
        self.initialised.store(true, Ordering::SeqCst);
        {
            let mut dsp = self.dsp.lock().unwrap_or_else(|e| e.into_inner());
            dsp.reset_stream_state();
        }
        let version = {
            let v = self.api_version.lock().unwrap_or_else(|e| e.into_inner()).clone();
            if v.is_empty() {
                "3.x".to_string()
            } else {
                v
            }
        };
        eprintln!(
            "[sdrplay] connected to SDRplay API {}: {} (serial {}, {:.1} MS/s)",
            version,
            info_snapshot.name,
            serial,
            sr as f64 / 1e6
        );
        Ok(())
    }

    /// Port of SdrplayDevice.close.
    fn close_sync(&self) -> Result<(), String> {
        if self.closing.load(Ordering::SeqCst)
            && self.session.lock().unwrap_or_else(|e| e.into_inner()).is_none()
        {
            return Ok(());
        }
        let was_init = self.initialised.load(Ordering::SeqCst);
        self.closing.store(true, Ordering::SeqCst);
        self.initialised.store(false, Ordering::SeqCst);
        {
            let mut g = self.lock_shared();
            g.active = false;
            g.closing = true;
        }
        self.shared.notify.notify_one();

        let sess_opt = self
            .session
            .lock()
            .unwrap_or_else(|e| e.into_inner())
            .take();
        if let Some(mut sess) = sess_opt {
            if was_init && !sess.handle.0.is_null() {
                let _ = unsafe { (sess.api.uninit)(sess.handle.0) };
            }
            let _ = unsafe { (sess.api.release_device)(&mut *sess.selected) };
            api_release(&sess.api);
        }
        self.closing.store(false, Ordering::SeqCst);
        {
            let mut g = self.lock_shared();
            StreamShared::clear_buffers(&mut g);
            g.closing = false;
            g.active = false;
        }
        self.info
            .lock()
            .unwrap_or_else(|e| e.into_inner())
            .connected = false;
        Ok(())
    }

    async fn read_inner(&self) -> Result<AudioChunk, String> {
        let mut block = self.take_iq_block().await?;
        // The sample rate (and therefore the block size) can change while
        // take_iq_block() is waiting; drop a block that was still sized for
        // the previous rate instead of mixing block lengths.
        while block.0.len() != self.block_samples.load(Ordering::SeqCst)
            || block.1.len() != block.0.len()
        {
            if !self.closing.load(Ordering::SeqCst) {
                block = self.take_iq_block().await?;
            } else {
                break;
            }
        }
        if block.0.is_empty() {
            return Err("SDRplay stream empty".to_string());
        }
        let dsp = self.dsp.clone();
        let wideband = self.wideband_iq.load(Ordering::SeqCst);
        let chunk = tokio::task::spawn_blocking(move || {
            let mut guard = dsp.lock().unwrap_or_else(|e| e.into_inner());
            process_block(&mut guard, &block.0, &block.1, wideband)
        })
        .await
        .map_err(|e| e.to_string())?;
        Ok(chunk)
    }
}

#[async_trait]
impl SdrDevice for SdrplayDevice {
    fn info(&self) -> SdrInfo {
        self.info.lock().unwrap_or_else(|e| e.into_inner()).clone()
    }

    fn sample_rate(&self) -> u32 {
        self.sample_rate.load(Ordering::SeqCst)
    }

    fn last_error(&self) -> String {
        self.last_error.lock().unwrap_or_else(|e| e.into_inner()).clone()
    }

    fn set_compute_mode(&self, mode: &str) {
        SdrplayDevice::set_compute_mode(self, mode);
    }

    fn set_wideband_iq_enabled(&self, enabled: bool) {
        SdrplayDevice::set_wideband_iq_enabled(self, enabled);
    }

    async fn open(&self) -> Result<(), String> {
        let res = self.open_sync();
        {
            let mut err = self.last_error.lock().unwrap_or_else(|e| e.into_inner());
            match &res {
                Ok(()) => err.clear(),
                Err(e) => *err = e.clone(),
            }
        }
        res
    }

    async fn close(&self) -> Result<(), String> {
        self.close_sync()
    }

    async fn tune(&self, freq: u64, mode: &str) -> Result<(), String> {
        {
            let mut dsp = self.dsp.lock().unwrap_or_else(|e| e.into_inner());
            if dsp.mode != mode {
                dsp.deemph = 0.0;
                dsp.base_tail.clear();
                dsp.mode = mode.to_string();
            }
            let changed = freq != dsp.freq || dsp.freq == 0;
            if !changed && dsp.offset_hz == 0.0 {
                return Ok(());
            }
            dsp.freq = freq;
            dsp.offset_hz = 0.0;
            dsp.mix_phase = 0.0;
            dsp.iq_tail.clear();
            dsp.decim_tail.clear();
            if changed {
                dsp.reset_filters();
            }
        }
        if self.initialised.load(Ordering::SeqCst) {
            {
                let guard = self.session.lock().unwrap_or_else(|e| e.into_inner());
                if let Some(sess) = guard.as_ref() {
                    let params = sess.params.0;
                    if !params.is_null() {
                        unsafe {
                            let rx = (*params).rx_channel_a;
                            if !rx.is_null() {
                                (*rx).tuner_params.rf_freq.rf_hz = freq as f64;
                            }
                        }
                    }
                }
            }
            // SDRplay API updates are applied on the service thread; the
            // callback's reset flag flushes any old-frequency samples.
            self.update(UPDATE_TUNER_FRF, true)?;
        }
        Ok(())
    }

    async fn read(&self) -> Result<AudioChunk, String> {
        let res = self.read_inner().await;
        if let Err(e) = &res {
            *self.last_error.lock().unwrap_or_else(|e| e.into_inner()) = e.clone();
        }
        res
    }

    async fn skip(&self) -> Result<(), String> {
        self.take_iq_block().await.map(|_| ())
    }

    async fn drain(&self) -> Result<usize, String> {
        let discarded = {
            let mut g = self.lock_shared();
            let d = g.samples;
            StreamShared::clear_buffers(&mut g);
            d
        };
        {
            let mut dsp = self.dsp.lock().unwrap_or_else(|e| e.into_inner());
            dsp.iq_tail.clear();
            dsp.decim_tail.clear();
            dsp.mix_phase = 0.0;
        }
        self.shared.notify.notify_one();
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
        let mut dsp = self.dsp.lock().unwrap_or_else(|e| e.into_inner());
        let text = fps.trim().to_lowercase();
        if text.is_empty() || text == "auto" || text == "0" || text == "none" || text == "off" {
            dsp.spectrum_min_interval = 0.0;
            return;
        }
        if let Ok(mut value) = text.replace(',', ".").parse::<f64>() {
            if !value.is_finite() || value <= 0.0 {
                return;
            }
            value = value.clamp(1.0, 60.0);
            // Aim slightly below the requested period so the gate lands on
            // the intended chunk boundary.
            dsp.spectrum_min_interval = (1.0 / value - 0.006).max(0.010);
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
        dsp.offset_hz = value;
        dsp.mix_phase = 0.0;
        dsp.iq_tail.clear();
        dsp.audio_tail.clear();
        dsp.base_tail.clear();
        dsp.decim_tail.clear();
        true
    }

    async fn set_gain(&self, db: Option<f64>) -> bool {
        match db {
            None => {
                *self.gain_db.lock().unwrap_or_else(|e| e.into_inner()) = None;
            }
            Some(v) => {
                if !v.is_finite() {
                    return false;
                }
                *self.gain_db.lock().unwrap_or_else(|e| e.into_inner()) =
                    Some(v.clamp(0.0, 50.0));
            }
        }
        {
            let gain = *self.gain_db.lock().unwrap_or_else(|e| e.into_inner());
            self.info
                .lock()
                .unwrap_or_else(|e| e.into_inner())
                .gain_db = gain.map(round1);
        }
        if self.initialised.load(Ordering::SeqCst) {
            {
                let guard = self.session.lock().unwrap_or_else(|e| e.into_inner());
                if let Some(sess) = guard.as_ref() {
                    self.apply_gain_fields(sess.params.0);
                }
            }
            let _ = self.update(UPDATE_TUNER_GR, false);
            let _ = self.update(UPDATE_CTRL_AGC, false);
        }
        self.dsp
            .lock()
            .unwrap_or_else(|e| e.into_inner())
            .reset_filters();
        true
    }

    async fn set_sample_rate(&self, hz: u32) -> bool {
        if !(SDRPLAY_MIN_RATE..=SDRPLAY_MAX_RATE).contains(&hz) {
            return false;
        }
        let cur = self.sample_rate.load(Ordering::SeqCst);
        if hz == cur
            && self.info.lock().unwrap_or_else(|e| e.into_inner()).sample_rate == hz as u64
        {
            return true;
        }
        let old = cur;
        self.sample_rate.store(hz, Ordering::SeqCst);
        self.dsp
            .lock()
            .unwrap_or_else(|e| e.into_inner())
            .sample_rate = hz;
        let new_block = calc_block_samples(hz);
        self.block_samples.store(new_block, Ordering::SeqCst);
        {
            let mut g = self.lock_shared();
            g.block_samples = new_block.max(1);
        }
        if self.initialised.load(Ordering::SeqCst) {
            let has_params = {
                let guard = self.session.lock().unwrap_or_else(|e| e.into_inner());
                match guard.as_ref() {
                    Some(sess) => {
                        let params = sess.params.0;
                        if !params.is_null() {
                            unsafe {
                                let dp = (*params).dev_params;
                                if !dp.is_null() {
                                    (*dp).fs_freq.fs_hz = hz as f64;
                                }
                                let rx = (*params).rx_channel_a;
                                if !rx.is_null() {
                                    (*rx).tuner_params.bw_type = bw_for_rate(hz);
                                }
                            }
                        }
                        true
                    }
                    None => false,
                }
            };
            if has_params {
                let ok = self.update(UPDATE_DEV_FS, false).unwrap_or(false);
                if ok {
                    let _ = self.update(UPDATE_TUNER_BW_TYPE, false);
                }
                if !ok {
                    // Some RSP/API combinations require a re-init for a new rate.
                    self.sample_rate.store(old, Ordering::SeqCst);
                    self.dsp
                        .lock()
                        .unwrap_or_else(|e| e.into_inner())
                        .sample_rate = old;
                    let old_block = calc_block_samples(old);
                    self.block_samples.store(old_block, Ordering::SeqCst);
                    {
                        let mut g = self.lock_shared();
                        g.block_samples = old_block.max(1);
                    }
                    {
                        let guard = self.session.lock().unwrap_or_else(|e| e.into_inner());
                        if let Some(sess) = guard.as_ref() {
                            let params = sess.params.0;
                            if !params.is_null() {
                                unsafe {
                                    let dp = (*params).dev_params;
                                    if !dp.is_null() {
                                        (*dp).fs_freq.fs_hz = old as f64;
                                    }
                                }
                            }
                        }
                    }
                    let _ = self.update(UPDATE_DEV_FS, false);
                    return false;
                }
                self.reset_stream_state();
            }
        }
        self.info
            .lock()
            .unwrap_or_else(|e| e.into_inner())
            .sample_rate = hz as u64;
        {
            let mut dsp = self.dsp.lock().unwrap_or_else(|e| e.into_inner());
            dsp.sample_rate = hz;
            dsp.filter_cache.clear();
        }
        true
    }

    fn set_iq_recording_enabled(&self, _enabled: bool) {
        // SDRplay always attaches cu8 IQ; nothing extra to toggle.
    }
}

// ---------------------------------------------------------------------------
// Tests: verify the C ABI layout against Python ctypes and exercise the DSP.
// ---------------------------------------------------------------------------
#[cfg(test)]
mod tests {
    use super::ffi::*;
    use super::*;
    use std::mem::{offset_of, size_of};

    #[test]
    fn ffi_layout_matches_python_ctypes() {
        assert_eq!(size_of::<DeviceT>(), 96);
        assert_eq!(offset_of!(DeviceT, ser_no), 0);
        assert_eq!(offset_of!(DeviceT, hw_ver), 64);
        assert_eq!(offset_of!(DeviceT, tuner), 68);
        assert_eq!(offset_of!(DeviceT, rsp_duo_mode), 72);
        assert_eq!(offset_of!(DeviceT, valid), 76);
        assert_eq!(offset_of!(DeviceT, rsp_duo_sample_freq), 80);
        assert_eq!(offset_of!(DeviceT, dev), 88);

        assert_eq!(size_of::<FsFreqT>(), 16);
        assert_eq!(offset_of!(FsFreqT, sync_update), 8);
        assert_eq!(offset_of!(FsFreqT, re_cal), 9);
        assert_eq!(size_of::<SyncUpdateT>(), 8);
        assert_eq!(size_of::<ResetFlagsT>(), 3);
        assert_eq!(size_of::<Rsp1aParamsT>(), 2);
        assert_eq!(size_of::<Rsp2ParamsT>(), 1);
        assert_eq!(size_of::<RspDuoParamsT>(), 4);
        assert_eq!(size_of::<RspDxParamsT>(), 12);
        assert_eq!(size_of::<DevParamsT>(), 64);
        assert_eq!(offset_of!(DevParamsT, ppm), 0);
        assert_eq!(offset_of!(DevParamsT, fs_freq), 8);
        assert_eq!(offset_of!(DevParamsT, sync_update), 24);
        assert_eq!(offset_of!(DevParamsT, reset_flags), 32);
        assert_eq!(offset_of!(DevParamsT, mode), 36);
        assert_eq!(offset_of!(DevParamsT, samples_per_pkt), 40);
        assert_eq!(offset_of!(DevParamsT, rsp1a_params), 44);
        assert_eq!(offset_of!(DevParamsT, rsp2_params), 46);
        assert_eq!(offset_of!(DevParamsT, rsp_duo_params), 48);
        assert_eq!(offset_of!(DevParamsT, rsp_dx_params), 52);

        assert_eq!(size_of::<GainValuesT>(), 12);
        assert_eq!(size_of::<GainT>(), 24);
        assert_eq!(offset_of!(GainT, gr_db), 0);
        assert_eq!(offset_of!(GainT, lna_state), 4);
        assert_eq!(offset_of!(GainT, sync_update), 5);
        assert_eq!(offset_of!(GainT, min_gr), 8);
        assert_eq!(offset_of!(GainT, gain_vals), 12);
        assert_eq!(size_of::<RfFreqT>(), 16);
        assert_eq!(offset_of!(RfFreqT, sync_update), 8);
        assert_eq!(size_of::<DcOffsetTunerT>(), 12);
        assert_eq!(size_of::<TunerParamsT>(), 72);
        assert_eq!(offset_of!(TunerParamsT, gain), 12);
        assert_eq!(offset_of!(TunerParamsT, rf_freq), 40);
        assert_eq!(offset_of!(TunerParamsT, dc_offset_tuner), 56);

        assert_eq!(size_of::<DcOffsetT>(), 2);
        assert_eq!(size_of::<DecimationT>(), 3);
        assert_eq!(size_of::<AgcT>(), 20);
        assert_eq!(offset_of!(AgcT, attack_ms), 8);
        assert_eq!(offset_of!(AgcT, sync_update), 16);
        assert_eq!(size_of::<ControlParamsT>(), 32);
        assert_eq!(offset_of!(ControlParamsT, decimation), 2);
        assert_eq!(offset_of!(ControlParamsT, agc), 8);
        assert_eq!(offset_of!(ControlParamsT, adsb_mode), 28);

        assert_eq!(size_of::<Rsp1aTunerParamsT>(), 1);
        assert_eq!(size_of::<Rsp2TunerParamsT>(), 16);
        assert_eq!(size_of::<RspDuoResetSlaveFlagsT>(), 2);
        assert_eq!(size_of::<RspDuoTunerParamsT>(), 16);
        assert_eq!(size_of::<RspDxTunerParamsT>(), 4);
        assert_eq!(size_of::<RxChannelParamsT>(), 144);
        assert_eq!(offset_of!(RxChannelParamsT, ctrl_params), 72);
        assert_eq!(offset_of!(RxChannelParamsT, rsp1a_tuner_params), 104);
        assert_eq!(offset_of!(RxChannelParamsT, rsp2_tuner_params), 108);
        assert_eq!(offset_of!(RxChannelParamsT, rsp_duo_tuner_params), 124);
        assert_eq!(offset_of!(RxChannelParamsT, rsp_dx_tuner_params), 140);
        assert_eq!(size_of::<DeviceParamsT>(), 24);
        assert_eq!(offset_of!(DeviceParamsT, rx_channel_a), 8);
        assert_eq!(offset_of!(DeviceParamsT, rx_channel_b), 16);

        assert_eq!(size_of::<StreamCbParamsT>(), 20);
        assert_eq!(offset_of!(StreamCbParamsT, num_samples), 16);
        assert_eq!(size_of::<GainCbParamT>(), 16);
        assert_eq!(size_of::<PowerOverloadCbParamT>(), 4);
        assert_eq!(size_of::<RspDuoModeCbParamT>(), 4);
        assert_eq!(size_of::<EventParamsT>(), 16);
        assert_eq!(size_of::<CallbackFnsT>(), 24);
        assert_eq!(size_of::<Option<StreamCbFn>>(), 8);
        assert_eq!(size_of::<Option<EventCbFn>>(), 8);
    }

    #[test]
    fn dsp_zero_block_produces_chunk_and_spectrum() {
        let mut dsp = Dsp::new(2_400_000);
        let block = 163_200usize;
        let iq = vec![Complex32::new(0.0, 0.0); block];
        let chunk = dsp.demod_iq(&iq);
        assert!(!chunk.pcm.is_empty());
        assert_eq!(chunk.spectrum_bins, SPECTRUM_BINS);
        assert_eq!(chunk.spectrum.as_ref().map(|s| s.len()), Some(SPECTRUM_BINS));
        assert_eq!(chunk.psd_span_hz, 2_400_000.0);
        assert_eq!(chunk.spectrum_span_hz, 2_400_000.0);
        assert_eq!(chunk.psd_db.as_ref().map(|p| p.len()), Some(SPECTRUM_BINS));
        assert!(chunk.noise_db.is_some());
        assert!(chunk.rssi <= -100.0);
        // 68 ms at 16 kHz = ~1088 samples = 2176 PCM bytes.
        assert!((chunk.pcm.len() as i64 - 2176).abs() <= 8);
    }

    #[test]
    fn dsp_all_modes_do_not_panic() {
        for mode in ["wfm", "nfm", "am", "usb", "lsb", "p25", "dmr", "nxdn", "nxdn96"] {
            let mut dsp = Dsp::new(2_400_000);
            dsp.mode = mode.to_string();
            dsp.freq = 100_000_000;
            let block = 163_200usize;
            let mut iq = vec![Complex32::new(0.0, 0.0); block];
            for (k, c) in iq.iter_mut().enumerate() {
                let ph = 2.0 * PI * 1000.0 * k as f64 / 2_400_000.0;
                *c = Complex32::new(ph.cos() as f32 * 0.25, ph.sin() as f32 * 0.25);
            }
            let chunk = dsp.demod_iq(&iq);
            if is_digital(mode) {
                assert!(chunk.pcm.is_empty());
                assert_eq!(chunk.digital_mode.as_deref(), Some(mode));
                let disc = chunk.digital_pcm.expect("digital pcm");
                assert!(!disc.is_empty());
                assert_eq!(disc.len() % 2, 0);
            } else {
                assert!(!chunk.pcm.is_empty());
                assert_eq!(chunk.pcm.len() % 2, 0);
            }
            // A second block must work with retained filter state.
            let chunk2 = dsp.demod_iq(&iq);
            assert!(chunk2.spectrum_bins == SPECTRUM_BINS || chunk2.spectrum.is_none());
        }
    }

    #[test]
    fn dsp_spectrum_modes_and_offset() {
        let mut dsp = Dsp::new(2_400_000);
        dsp.mode = "wfm".into();
        dsp.compute_mode = "spectrum".into();
        let block = 163_200usize;
        let iq = vec![Complex32::new(0.1, -0.05); block];
        let chunk = dsp.demod_iq(&iq);
        assert!(chunk.pcm.is_empty());
        assert_eq!(chunk.spectrum_bins, SPECTRUM_BINS);
        assert!(chunk.psd_db.is_some());
        dsp.compute_mode = "skip".into();
        let skip = dsp.demod_iq(&iq);
        assert!(skip.pcm.is_empty());
        assert!(skip.spectrum.is_none());
        assert_eq!(skip.rssi, -100.0);
        dsp.compute_mode = "full".into();
        dsp.offset_hz = 250_000.0;
        let ch = dsp.demod_iq(&iq);
        assert!(!ch.pcm.is_empty());
    }

    #[test]
    fn api_smoke_when_installed() {
        // Exercises DLL discovery, symbol binding, Open/Lock/GetDevices/Unlock
        // and Close.  Machines without the SDRplay API simply skip this.
        if let Some(path) = find_library() {
            assert!(!path.is_empty());
            let devs = list_devices();
            eprintln!("SDRplay API at {} enumerated {} device(s)", path, devs.len());
        }
    }
}
