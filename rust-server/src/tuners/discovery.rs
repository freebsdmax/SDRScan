// SPDX-License-Identifier: GPL-3.0-or-later
//! Automatic SDR discovery and rtl_tcp process management
//! (port of tuners/discovery.py, Windows subset).
//!
//! In `auto` mode the server enumerates direct librtlsdr dongles (or starts
//! local `rtl_tcp` helpers per dongle when the direct library is missing),
//! SDRplay RSP receivers, Fobos SDR and HackRF One receivers, and combines all
//! found receivers into one [`MultiDevice`] panorama. A background watcher
//! adds hot-plugged receivers while the server is running.
use super::base::SdrDevice;
use super::multi::MultiDevice;
use super::{fobos, hackrf, mock, rtlsdr, rtltcp, sdrplay};
use crate::config;
use std::collections::{HashMap, HashSet};
use std::path::{Path, PathBuf};
use std::process::{Child, Command, Stdio};
use std::sync::atomic::{AtomicBool, AtomicUsize, Ordering};
use std::sync::{Arc, Mutex};
use std::time::{Duration, Instant};
use tokio::task::JoinHandle;

pub const LOCAL_HOST: &str = "127.0.0.1";
const MAX_RTL_DEVICES: usize = 8;
const CREATE_NO_WINDOW: u32 = 0x0800_0000;

// ---------------------------------------------------------------------------
// Small process helpers
// ---------------------------------------------------------------------------
fn command_no_window(program: &str, args: &[&str]) -> Command {
    let mut cmd = Command::new(program);
    cmd.args(args);
    #[cfg(windows)]
    {
        use std::os::windows::process::CommandExt;
        cmd.creation_flags(CREATE_NO_WINDOW);
    }
    cmd
}

fn run_powershell(script: &str, timeout: Duration) -> Option<String> {
    let mut cmd = command_no_window(
        "powershell",
        &["-NoProfile", "-NonInteractive", "-Command", script],
    );
    cmd.stdin(Stdio::null()).stdout(Stdio::piped()).stderr(Stdio::null());
    let mut child = cmd.spawn().ok()?;
    let start = Instant::now();
    loop {
        match child.try_wait() {
            Ok(Some(_)) => break,
            Ok(None) => {
                if start.elapsed() >= timeout {
                    let _ = child.kill();
                    let _ = child.wait();
                    return None;
                }
                std::thread::sleep(Duration::from_millis(20));
            }
            Err(_) => {
                let _ = child.kill();
                let _ = child.wait();
                return None;
            }
        }
    }
    let mut out = String::new();
    if let Some(mut stdout) = child.stdout.take() {
        use std::io::Read;
        let _ = stdout.read_to_string(&mut out);
    }
    Some(out)
}

// ---------------------------------------------------------------------------
// rtl_tcp executable / device discovery
// ---------------------------------------------------------------------------
fn which_in_path(name: &str) -> Option<PathBuf> {
    let paths = std::env::var_os("PATH")?;
    for dir in std::env::split_paths(&paths) {
        let candidate = dir.join(name);
        if candidate.is_file() {
            return Some(candidate);
        }
    }
    None
}

/// Locate rtl_tcp beside the server, in the vendor tree or on PATH.
pub fn find_rtl_tcp_exe(cfg: &config::Config) -> Option<PathBuf> {
    let names: &[&str] = if cfg!(windows) {
        &["rtl_tcp.exe", "rtl_tcp"]
    } else {
        &["rtl_tcp"]
    };
    let mut candidates: Vec<PathBuf> = Vec::new();
    let raw = cfg.rtl_tcp_exe.trim().trim_matches('"').to_string();
    if !raw.is_empty() {
        let p = PathBuf::from(&raw);
        if p.is_absolute() {
            candidates.push(p);
        } else if let Some(found) = which_in_path(&raw) {
            candidates.push(found);
        } else {
            candidates.push(p);
        }
    }
    let mut roots: Vec<PathBuf> = Vec::new();
    if let Ok(exe) = std::env::current_exe() {
        if let Some(dir) = exe.parent() {
            roots.push(dir.to_path_buf());
            let mut cur = dir.to_path_buf();
            for _ in 0..5 {
                if let Some(parent) = cur.parent() {
                    cur = parent.to_path_buf();
                    roots.push(cur.clone());
                } else {
                    break;
                }
            }
        }
    }
    roots.push(cfg.base_dir.clone());
    if let Ok(cwd) = std::env::current_dir() {
        roots.push(cwd);
    }
    for root in &roots {
        for sub in [
            PathBuf::from("."),
            PathBuf::from("vendor").join("windows-rtlsdr"),
            PathBuf::from("vendor").join("rtlsdr"),
            PathBuf::from("windows-rtlsdr"),
        ] {
            for name in names {
                candidates.push(root.join(&sub).join(name));
            }
        }
    }
    for name in names {
        if let Some(found) = which_in_path(name) {
            candidates.push(found);
        }
    }
    let mut seen: HashSet<String> = HashSet::new();
    for candidate in candidates {
        let key = candidate
            .canonicalize()
            .unwrap_or_else(|_| candidate.clone())
            .to_string_lossy()
            .to_lowercase();
        if !seen.insert(key) {
            continue;
        }
        if candidate.is_file() {
            return Some(candidate);
        }
    }
    None
}

#[cfg(windows)]
pub fn enumerate_rtl_count() -> Option<usize> {
    let script = "$ids = Get-PnpDevice -PresentOnly -ErrorAction SilentlyContinue | \
        Where-Object { $_.InstanceId -match 'VID_0BDA&PID_(2832|2838|2880)' -and $_.InstanceId -notmatch '&MI_' } | \
        ForEach-Object { $_.InstanceId }; \
        if ($ids) { $ids | Sort-Object -Unique }";
    let res = run_powershell(script, Duration::from_secs(6))?;
    let ids: HashSet<String> = res
        .lines()
        .map(|l| l.trim().to_string())
        .filter(|l| l.to_uppercase().contains("VID_0BDA"))
        .collect();
    Some(ids.len())
}

#[cfg(not(windows))]
pub fn enumerate_rtl_count() -> Option<usize> {
    let base = Path::new("/sys/bus/usb/devices");
    if !base.exists() {
        return None;
    }
    let mut found: HashSet<(String, String, String)> = HashSet::new();
    if let Ok(rd) = std::fs::read_dir(base) {
        for entry in rd.flatten() {
            let vid = std::fs::read_to_string(entry.path().join("idVendor"))
                .map(|s| s.trim().to_lowercase())
                .unwrap_or_default();
            let pid = std::fs::read_to_string(entry.path().join("idProduct"))
                .map(|s| s.trim().to_lowercase())
                .unwrap_or_default();
            if vid == "0bda" && ["2832", "2838", "2880"].contains(&pid.as_str()) {
                found.insert((
                    vid,
                    pid,
                    entry.file_name().to_string_lossy().to_string(),
                ));
            }
        }
    }
    Some(found.len())
}

#[cfg(not(windows))]
fn sysfs_vid_counts() -> Option<(usize, usize, usize, usize, usize)> {
    let base = Path::new("/sys/bus/usb/devices");
    if !base.exists() {
        return None;
    }
    let (mut rtl, mut rsp, mut fobos, mut hackrf, mut b200) = (0, 0, 0, 0, 0);
    if let Ok(rd) = std::fs::read_dir(base) {
        for entry in rd.flatten() {
            let vid = std::fs::read_to_string(entry.path().join("idVendor"))
                .map(|s| s.trim().to_lowercase())
                .unwrap_or_default();
            let pid = std::fs::read_to_string(entry.path().join("idProduct"))
                .map(|s| s.trim().to_lowercase())
                .unwrap_or_default();
            if vid == "0bda" && ["2832", "2838", "2880"].contains(&pid.as_str()) {
                rtl += 1;
            } else if vid == "1df7" {
                rsp += 1;
            } else if vid == "16d0" && pid == "132e" {
                fobos += 1;
            } else if vid == "1d50" && ["6089", "604b", "cc15"].contains(&pid.as_str()) {
                hackrf += 1;
            } else if vid == "2500" {
                b200 += 1;
            }
        }
    }
    Some((rtl, rsp, fobos, hackrf, b200))
}

/// USB counts for (RTL-SDR, SDRplay, Fobos, HackRF, B200).  `None` means the
/// enumeration itself failed (PowerShell timeout/error, missing sysfs): the
/// hot-plug watcher must then keep the current slots instead of treating the
/// receivers as unplugged.
pub fn enumerate_usb_counts() -> Option<(usize, usize, usize, usize, usize)> {
    #[cfg(windows)]
    {
        let script = "$rtl=@(); $rsp=@(); $fobos=@(); $hackrf=@(); $b200=@(); \
            Get-PnpDevice -PresentOnly -ErrorAction SilentlyContinue | \
            Where-Object { $_.InstanceId -notmatch '&MI_' } | ForEach-Object { \
              if ($_.InstanceId -match 'VID_0BDA&PID_(2832|2838|2880)') { $rtl += $_.InstanceId } \
              elseif ($_.InstanceId -match 'VID_1DF7') { $rsp += $_.InstanceId } \
              elseif ($_.InstanceId -match 'VID_16D0&PID_132E') { $fobos += $_.InstanceId } \
              elseif ($_.InstanceId -match 'VID_1D50&PID_(6089|604B|CC15)') { $hackrf += $_.InstanceId } \
              elseif ($_.InstanceId -match 'VID_2500') { $b200 += $_.InstanceId } \
            }; \
            'RTL=' + (($rtl | Sort-Object -Unique) -join ';'); \
            'RSP=' + (($rsp | Sort-Object -Unique) -join ';'); \
            'FOBOS=' + (($fobos | Sort-Object -Unique) -join ';'); \
            'HACKRF=' + (($hackrf | Sort-Object -Unique) -join ';'); \
            'B200=' + (($b200 | Sort-Object -Unique) -join ';')";
        let out = run_powershell(script, Duration::from_secs(8))?;
        let mut rtl = 0usize;
        let mut rsp = 0usize;
        let mut fobos = 0usize;
        let mut hackrf = 0usize;
        let mut b200 = 0usize;
        let mut parsed = 0usize;
        let count_items = |text: &str| {
            text.split(';').filter(|x| !x.trim().is_empty()).count()
        };
        for line in out.lines() {
            let line = line.trim();
            if let Some(rest) = line.strip_prefix("RTL=") {
                rtl = count_items(rest);
                parsed += 1;
            } else if let Some(rest) = line.strip_prefix("RSP=") {
                rsp = count_items(rest);
                parsed += 1;
            } else if let Some(rest) = line.strip_prefix("FOBOS=") {
                fobos = count_items(rest);
                parsed += 1;
            } else if let Some(rest) = line.strip_prefix("HACKRF=") {
                hackrf = count_items(rest);
                parsed += 1;
            } else if let Some(rest) = line.strip_prefix("B200=") {
                b200 = count_items(rest);
                parsed += 1;
            }
        }
        if parsed < 5 {
            return None;
        }
        Some((rtl, rsp, fobos, hackrf, b200))
    }
    #[cfg(not(windows))]
    {
        sysfs_vid_counts()
    }
}

pub fn enumerate_sdrplay_count() -> usize {
    #[cfg(windows)]
    {
        let script = "$ids = Get-PnpDevice -PresentOnly -ErrorAction SilentlyContinue | \
            Where-Object { $_.InstanceId -match 'VID_1DF7' -and $_.InstanceId -notmatch '&MI_' } | \
            ForEach-Object { $_.InstanceId }; \
            if ($ids) { $ids | Sort-Object -Unique }";
        let Some(out) = run_powershell(script, Duration::from_secs(6)) else {
            return 0;
        };
        out.lines()
            .map(|l| l.trim())
            .filter(|l| l.to_uppercase().contains("VID_1DF7"))
            .collect::<HashSet<_>>()
            .len()
    }
    #[cfg(not(windows))]
    {
        enumerate_usb_counts().map(|c| c.1).unwrap_or(0)
    }
}

pub fn enumerate_fobos_count() -> usize {
    #[cfg(windows)]
    {
        let script = "$ids = Get-PnpDevice -PresentOnly -ErrorAction SilentlyContinue | \
            Where-Object { $_.InstanceId -match 'VID_16D0&PID_132E' } | \
            ForEach-Object { $_.InstanceId }; \
            if ($ids) { $ids | Sort-Object -Unique }";
        let Some(out) = run_powershell(script, Duration::from_secs(6)) else {
            return 0;
        };
        out.lines()
            .map(|l| l.trim())
            .filter(|l| {
                let u = l.to_uppercase();
                u.contains("VID_16D0") && u.contains("PID_132E")
            })
            .collect::<HashSet<_>>()
            .len()
    }
    #[cfg(not(windows))]
    {
        enumerate_usb_counts().map(|c| c.2).unwrap_or(0)
    }
}

pub fn enumerate_hackrf_count() -> usize {
    #[cfg(windows)]
    {
        let script = "$ids = Get-PnpDevice -PresentOnly -ErrorAction SilentlyContinue | \
            Where-Object { $_.InstanceId -match 'VID_1D50&PID_(6089|604B|CC15)' -and $_.InstanceId -notmatch '&MI_' } | \
            ForEach-Object { $_.InstanceId }; \
            if ($ids) { $ids | Sort-Object -Unique }";
        let Some(out) = run_powershell(script, Duration::from_secs(6)) else {
            return 0;
        };
        out.lines()
            .map(|l| l.trim())
            .filter(|l| l.to_uppercase().contains("VID_1D50"))
            .collect::<HashSet<_>>()
            .len()
    }
    #[cfg(not(windows))]
    {
        enumerate_usb_counts().map(|c| c.3).unwrap_or(0)
    }
}

pub fn enumerate_b200_count() -> usize {
    #[cfg(windows)]
    {
        let script = "$ids = Get-PnpDevice -PresentOnly -ErrorAction SilentlyContinue | \
            Where-Object { $_.InstanceId -match 'VID_2500' -and $_.InstanceId -notmatch '&MI_' } | \
            ForEach-Object { $_.InstanceId }; \
            if ($ids) { $ids | Sort-Object -Unique }";
        let Some(out) = run_powershell(script, Duration::from_secs(6)) else {
            return 0;
        };
        out.lines()
            .map(|l| l.trim())
            .filter(|l| l.to_uppercase().contains("VID_2500"))
            .collect::<HashSet<_>>()
            .len()
    }
    #[cfg(not(windows))]
    {
        enumerate_usb_counts().map(|c| c.4).unwrap_or(0)
    }
}

/// Parse `host:port,host:port` endpoint lists (also shorthand `1234`).
pub fn parse_rtl_endpoints(raw: &str) -> Vec<(String, u16)> {
    let mut result: Vec<(String, u16)> = Vec::new();
    for token in raw.trim().split(|c: char| c == ',' || c == ';' || c.is_whitespace()) {
        let token = token.trim();
        if token.is_empty() || token.starts_with('#') {
            continue;
        }
        let (host, port_text) = match token.rsplit_once(':') {
            Some((h, p)) => {
                let h = h.trim();
                (if h.is_empty() { LOCAL_HOST.to_string() } else { h.to_string() }, p)
            }
            None => (LOCAL_HOST.to_string(), token),
        };
        let Ok(port) = port_text.parse::<i64>() else { continue };
        if !(1..=65535).contains(&port) {
            continue;
        }
        let key = (host, port as u16);
        if !result.contains(&key) {
            result.push(key);
        }
    }
    result
}

pub fn read_rtl_endpoints_file(path: &Path) -> Option<Vec<(String, u16)>> {
    let text = std::fs::read_to_string(path).ok()?;
    Some(parse_rtl_endpoints(&text))
}

/// One typed receiver endpoint written by the Android USB layer.
#[derive(Clone, Debug, PartialEq, Eq)]
pub struct AndroidEndpoint {
    pub kind: String,
    pub host: String,
    pub port: u16,
}

impl AndroidEndpoint {
    pub fn key(&self) -> String {
        format!("{}:{}:{}", self.kind, self.host, self.port)
    }
}

/// Parse typed Android endpoint lines: `rtl host:port`, `sdrplay host:port`,
/// `b200 host:port`, `fobos host:port`, `hackrf host:port`.  Plain
/// `host:port` stays RTL-SDR (rtl_tcp).
pub fn parse_android_endpoints(raw: &str) -> Vec<AndroidEndpoint> {
    let mut result: Vec<AndroidEndpoint> = Vec::new();
    let mut seen: HashSet<String> = HashSet::new();
    for line in raw.lines() {
        let line = line.split('#').next().unwrap_or("").trim();
        if line.is_empty() {
            continue;
        }
        let mut pending: Option<&'static str> = None;
        for token in line.split(|c: char| c == ',' || c == ';' || c.is_whitespace()) {
            let token = token.trim();
            if token.is_empty() {
                continue;
            }
            let low = token.to_ascii_lowercase();
            let kind = match low.as_str() {
                "rtl" | "rtltcp" | "rtl_tcp" => Some("rtltcp"),
                "sdrplay" | "sdrplay_bridge" | "bridge" => Some("sdrplay"),
                "fobos" | "fobos_sdr" => Some("fobos"),
                "hackrf" | "hackrf_one" => Some("hackrf"),
                "b200" | "uhd" | "usrp" => Some("b200"),
                _ => None,
            };
            if let Some(k) = kind {
                pending = Some(k);
                continue;
            }
            let (host, port_text) = match token.rsplit_once(':') {
                Some((h, p)) => {
                    let host = h.trim();
                    (if host.is_empty() { "127.0.0.1" } else { host }, p)
                }
                None => ("127.0.0.1", token),
            };
            let Ok(port) = port_text.parse::<i64>() else {
                continue;
            };
            if !(1..=65535).contains(&port) {
                continue;
            }
            let ep = AndroidEndpoint {
                kind: pending.take().unwrap_or("rtltcp").to_string(),
                host: host.to_string(),
                port: port as u16,
            };
            if seen.insert(ep.key()) {
                result.push(ep);
            }
        }
    }
    result
}

pub fn read_android_endpoints_file(path: &Path) -> Option<Vec<AndroidEndpoint>> {
    let text = std::fs::read_to_string(path).ok()?;
    Some(parse_android_endpoints(&text))
}

fn free_port(start: u32, used: &mut HashSet<u16>) -> Option<u16> {
    let start = start.max(1024);
    let end = (start + 200).min(65535);
    for port in start..end {
        let p = port as u16;
        if used.contains(&p) {
            continue;
        }
        if std::net::TcpListener::bind((LOCAL_HOST, p)).is_ok() {
            used.insert(p);
            return Some(p);
        }
    }
    None
}

fn spawn_rtl(exe: &Path, index: usize, port: u16) -> Option<Child> {
    let mut cmd = command_no_window(
        &exe.to_string_lossy(),
        &[
            "-a",
            LOCAL_HOST,
            "-p",
            &port.to_string(),
            "-d",
            &index.to_string(),
        ],
    );
    if let Some(parent) = exe.parent() {
        cmd.current_dir(parent);
    }
    cmd.stdin(Stdio::null()).stdout(Stdio::null()).stderr(Stdio::null());
    match cmd.spawn() {
        Ok(child) => Some(child),
        Err(e) => {
            eprintln!("[discovery] cannot start {}: {e}", exe.display());
            None
        }
    }
}

/// Wait briefly for rtl_tcp to fail on a missing dongle.
///
/// Do NOT connect here: the Windows rtl_tcp build serves a single client and
/// stays stuck after a probe connection closes, so the first real connection
/// must be made by RtltcpDevice.
async fn rtl_alive(proc: &mut Child, timeout: f64) -> bool {
    let deadline = Instant::now() + Duration::from_secs_f64(timeout.max(0.0));
    while Instant::now() < deadline {
        match proc.try_wait() {
            Ok(Some(_)) => return false,
            Ok(None) => {}
            Err(_) => return false,
        }
        tokio::time::sleep(Duration::from_millis(50)).await;
    }
    matches!(proc.try_wait(), Ok(None))
}

fn kill_process(child: &mut Option<Child>) {
    if let Some(mut proc) = child.take() {
        if matches!(proc.try_wait(), Ok(Some(_))) {
            return;
        }
        let _ = proc.kill();
        let _ = proc.wait();
    }
}

// ---------------------------------------------------------------------------
// RtlProcessManager
// ---------------------------------------------------------------------------
struct RtlEntry {
    index: usize,
    port: u16,
    process: Mutex<Option<Child>>,
    last_start: Mutex<Instant>,
}

impl RtlEntry {
    fn new(index: usize, port: u16, process: Option<Child>) -> Arc<Self> {
        Arc::new(Self {
            index,
            port,
            process: Mutex::new(process),
            last_start: Mutex::new(Instant::now()),
        })
    }

    fn is_alive(&self) -> bool {
        let mut guard = self.process.lock().unwrap_or_else(|e| e.into_inner());
        match guard.as_mut() {
            Some(proc) => matches!(proc.try_wait(), Ok(None)),
            None => false,
        }
    }
}

/// Owns the local rtl_tcp processes started for automatic discovery.
pub struct RtlProcessManager {
    entries: Mutex<Vec<Arc<RtlEntry>>>,
    exe: Mutex<Option<PathBuf>>,
    monitor: Mutex<Option<JoinHandle<()>>>,
    closing: AtomicBool,
}

impl RtlProcessManager {
    pub fn new() -> Arc<Self> {
        Arc::new(Self {
            entries: Mutex::new(Vec::new()),
            exe: Mutex::new(None),
            monitor: Mutex::new(None),
            closing: AtomicBool::new(false),
        })
    }

    pub fn endpoints(&self) -> Vec<(String, u16, usize)> {
        self.entries
            .lock()
            .unwrap_or_else(|e| e.into_inner())
            .iter()
            .map(|e| (LOCAL_HOST.to_string(), e.port, e.index))
            .collect()
    }

    pub fn entry_indices(&self) -> HashSet<usize> {
        self.entries
            .lock()
            .unwrap_or_else(|e| e.into_inner())
            .iter()
            .map(|e| e.index)
            .collect()
    }

    fn entries_snapshot(&self) -> Vec<Arc<RtlEntry>> {
        self.entries
            .lock()
            .unwrap_or_else(|e| e.into_inner())
            .clone()
    }

    fn start_monitor(self: &Arc<Self>) {
        let mut guard = self.monitor.lock().unwrap_or_else(|e| e.into_inner());
        if guard.is_some() {
            return;
        }
        self.closing.store(false, Ordering::SeqCst);
        let manager = self.clone();
        *guard = Some(tokio::spawn(async move {
            manager.monitor_loop().await;
        }));
    }

    pub async fn restart_index(self: &Arc<Self>, index: usize) {
        if self.closing.load(Ordering::SeqCst) {
            return;
        }
        let Some(entry) = self
            .entries_snapshot()
            .into_iter()
            .find(|e| e.index == index)
        else {
            return;
        };
        let proc = entry.process.lock().unwrap_or_else(|e| e.into_inner()).take();
        let Some(mut proc) = proc else { return };
        *entry.last_start.lock().unwrap_or_else(|e| e.into_inner()) = Instant::now();
        let _ = tokio::task::spawn_blocking(move || {
            let _ = proc.kill();
            let _ = proc.wait();
        })
        .await;
        *entry.last_start.lock().unwrap_or_else(|e| e.into_inner()) =
            Instant::now() - Duration::from_secs(10);
        eprintln!(
            "[discovery] restarting rtl_tcp for RTL-SDR #{index} after stream failure"
        );
    }

    pub async fn sync_new(self: &Arc<Self>, rtl_count: Option<usize>) -> Vec<(String, u16, usize)> {
        if self.closing.load(Ordering::SeqCst) {
            return Vec::new();
        }
        {
            let mut exe_guard = self.exe.lock().unwrap_or_else(|e| e.into_inner());
            if exe_guard.is_none() {
                *exe_guard = find_rtl_tcp_exe(&config::global());
            }
        }
        let exe = self.exe.lock().unwrap_or_else(|e| e.into_inner()).clone();
        let Some(exe) = exe else { return Vec::new() };
        let count = match rtl_count {
            Some(c) => c,
            None => match tokio::task::spawn_blocking(enumerate_rtl_count).await {
                Ok(Some(c)) => c,
                _ => 0,
            },
        };
        if count == 0 {
            return Vec::new();
        }
        let existing: HashSet<usize> = self.entry_indices();
        let mut used: HashSet<u16> = self
            .entries_snapshot()
            .iter()
            .map(|e| e.port)
            .collect();
        let base = config::global().rtl_tcp_port as u32;
        let mut added = Vec::new();
        for index in 0..count.min(MAX_RTL_DEVICES) {
            if existing.contains(&index) {
                continue;
            }
            let Some(port) = free_port(base + index as u32, &mut used) else {
                eprintln!("[discovery] no free local port for rtl_tcp");
                break;
            };
            let mut proc = spawn_rtl(&exe, index, port);
            let alive = match proc.as_mut() {
                Some(p) => rtl_alive(p, 0.8).await,
                None => false,
            };
            if alive {
                eprintln!(
                    "[discovery] hot-plug rtl_tcp for RTL-SDR #{index} on {LOCAL_HOST}:{port}"
                );
                self.entries
                    .lock()
                    .unwrap_or_else(|e| e.into_inner())
                    .push(RtlEntry::new(index, port, proc));
            } else {
                kill_process(&mut proc);
                self.entries
                    .lock()
                    .unwrap_or_else(|e| e.into_inner())
                    .push(RtlEntry::new(index, port, None));
            }
            added.push((LOCAL_HOST.to_string(), port, index));
        }
        if !self.entries_snapshot().is_empty() {
            self.start_monitor();
        }
        added
    }

    pub async fn start(self: &Arc<Self>) -> Vec<(String, u16, usize)> {
        if !config::global().auto_rtl_tcp {
            eprintln!("[discovery] rtl_tcp auto-start disabled");
            return Vec::new();
        }
        let base = config::global().rtl_tcp_port as u32;
        let count = tokio::task::spawn_blocking(enumerate_rtl_count).await.unwrap_or(None);
        if let Some(c) = count {
            eprintln!("[discovery] detected {c} RTL-SDR dongle(s)");
        }
        let exe = find_rtl_tcp_exe(&config::global());
        let mut used: HashSet<u16> = HashSet::new();
        let Some(exe) = exe else {
            if let Some(c) = count.filter(|c| *c > 0) {
                eprintln!(
                    "[discovery] rtl_tcp executable not found for {c} RTL-SDR dongle(s)"
                );
                for index in 0..c.min(MAX_RTL_DEVICES) {
                    let Some(port) = free_port(base + index as u32, &mut used) else {
                        eprintln!("[discovery] no free local port for rtl_tcp");
                        break;
                    };
                    self.entries
                        .lock()
                        .unwrap_or_else(|e| e.into_inner())
                        .push(RtlEntry::new(index, port, None));
                }
            } else {
                eprintln!("[discovery] rtl_tcp executable not found; skipping RTL-SDR auto-start");
            }
            return self.endpoints();
        };
        *self.exe.lock().unwrap_or_else(|e| e.into_inner()) = Some(exe.clone());
        let (indices, probe): (Vec<usize>, bool) = match count {
            None => ((0..MAX_RTL_DEVICES).collect(), true),
            Some(c) => ((0..c.min(MAX_RTL_DEVICES)).collect(), false),
        };
        for index in indices {
            if self.closing.load(Ordering::SeqCst) {
                break;
            }
            let Some(port) = free_port(base + index as u32, &mut used) else {
                eprintln!("[discovery] no free local port for rtl_tcp");
                break;
            };
            if self.closing.load(Ordering::SeqCst) {
                break;
            }
            let mut proc = spawn_rtl(&exe, index, port);
            let alive = match proc.as_mut() {
                Some(p) => rtl_alive(p, 0.8).await,
                None => false,
            };
            if alive {
                self.entries
                    .lock()
                    .unwrap_or_else(|e| e.into_inner())
                    .push(RtlEntry::new(index, port, proc));
                eprintln!(
                    "[discovery] rtl_tcp for RTL-SDR #{index} on {LOCAL_HOST}:{port}"
                );
            } else {
                kill_process(&mut proc);
                if probe {
                    break;
                }
                self.entries
                    .lock()
                    .unwrap_or_else(|e| e.into_inner())
                    .push(RtlEntry::new(index, port, None));
            }
        }
        if !self.entries_snapshot().is_empty() {
            self.start_monitor();
        }
        self.endpoints()
    }

    async fn monitor_loop(self: Arc<Self>) {
        while !self.closing.load(Ordering::SeqCst) {
            tokio::time::sleep(Duration::from_secs(1)).await;
            if self.closing.load(Ordering::SeqCst) {
                return;
            }
            let now = Instant::now();
            for entry in self.entries_snapshot() {
                if self.closing.load(Ordering::SeqCst) {
                    return;
                }
                let alive = entry.is_alive();
                let due = {
                    let last = entry.last_start.lock().unwrap_or_else(|e| e.into_inner());
                    now.duration_since(*last) >= Duration::from_secs(3)
                };
                let exe = self.exe.lock().unwrap_or_else(|e| e.into_inner()).clone();
                if alive || !due {
                    continue;
                }
                let Some(exe) = exe else { continue };
                *entry.last_start.lock().unwrap_or_else(|e| e.into_inner()) = now;
                let mut proc = spawn_rtl(&exe, entry.index, entry.port);
                let ready = match proc.as_mut() {
                    Some(p) => rtl_alive(p, 0.8).await,
                    None => false,
                };
                if self.closing.load(Ordering::SeqCst) {
                    kill_process(&mut proc);
                    return;
                }
                if ready {
                    *entry.process.lock().unwrap_or_else(|e| e.into_inner()) = proc;
                    eprintln!(
                        "[discovery] rtl_tcp for RTL-SDR #{} restarted on port {}",
                        entry.index, entry.port
                    );
                } else {
                    kill_process(&mut proc);
                    *entry.process.lock().unwrap_or_else(|e| e.into_inner()) = None;
                }
            }
        }
    }

    pub async fn close(&self) {
        self.closing.store(true, Ordering::SeqCst);
        let monitor = self.monitor.lock().unwrap_or_else(|e| e.into_inner()).take();
        if let Some(handle) = monitor {
            handle.abort();
            let _ = handle.await;
        }
        let entries = std::mem::take(&mut *self.entries.lock().unwrap_or_else(|e| e.into_inner()));
        for entry in entries {
            let mut guard = entry.process.lock().unwrap_or_else(|e| e.into_inner());
            kill_process(&mut guard);
        }
    }
}

impl Drop for RtlProcessManager {
    fn drop(&mut self) {
        self.closing.store(true, Ordering::SeqCst);
        if let Ok(mut m) = self.monitor.lock() {
            if let Some(handle) = m.take() {
                handle.abort();
            }
        }
        if let Ok(mut entries) = self.entries.lock() {
            for entry in entries.iter() {
                if let Ok(mut guard) = entry.process.lock() {
                    kill_process(&mut guard);
                }
            }
            entries.clear();
        }
    }
}

// ---------------------------------------------------------------------------
// AutoDiscovery: hot-plug watcher for a running MultiDevice
// ---------------------------------------------------------------------------
pub struct AutoDiscovery {
    pub device: Arc<MultiDevice>,
    pub manager: Arc<RtlProcessManager>,
    task: Mutex<Option<JoinHandle<()>>>,
    closing: AtomicBool,
    rtl_indices: Mutex<HashSet<usize>>,
    direct_rtl: bool,
    extra_rsp: AtomicUsize,
    extra_fobos: AtomicUsize,
    extra_hackrf: AtomicUsize,
    extra_b200: AtomicUsize,
    /// Consecutive scans in which a slot id was not enumerated (2 = remove).
    missing: Mutex<HashMap<String, u32>>,
    /// Last time a disconnected slot was recreated after a USB replug.
    replug_at: Mutex<HashMap<String, Instant>>,
    scan_tick: AtomicUsize,
}

#[derive(Debug, Clone, Copy, PartialEq, Eq)]
enum B200ScanAction {
    /// Keep current slots untouched (pump is opening/reconnecting or nothing changed).
    LeaveAsIs,
    /// No B200 slots yet: enumerate UHD, or create one stable placeholder.
    DiscoverInitial,
    /// A connected placeholder is already streaming; keep its id stable.
    KeepConnectedPlaceholder,
    /// All slots connected, real + duplicate placeholder: remove placeholder(s).
    RemoveConnectedPlaceholders,
    /// All real slots connected but USB count is higher: look only for new real serials.
    EnumerateForNewReal,
}

/// Decide what the B200 hot-plug watcher may do on this scan.  Kept pure so
/// replug scenarios (PnP over-count, placeholder + real slot) are unit-tested.
fn b200_scan_action(usb_count: usize, slots: &[(bool, bool)]) -> B200ScanAction {
    if usb_count == 0 {
        return B200ScanAction::LeaveAsIs;
    }
    if slots.is_empty() {
        return B200ScanAction::DiscoverInitial;
    }
    // A slot is only "connected" after open+tune finished; while a worker is
    // opening (firmware/FPGA load) never remove or recreate anything.
    if slots.iter().any(|&(_, connected)| !connected) {
        return B200ScanAction::LeaveAsIs;
    }
    let real_count = slots.iter().filter(|&&(wait, _)| !wait).count();
    if real_count == 0 {
        return B200ScanAction::KeepConnectedPlaceholder;
    }
    if slots.iter().any(|&(wait, _)| wait) {
        return B200ScanAction::RemoveConnectedPlaceholders;
    }
    if usb_count <= real_count {
        B200ScanAction::LeaveAsIs
    } else {
        B200ScanAction::EnumerateForNewReal
    }
}

impl AutoDiscovery {
    pub fn new(device: Arc<MultiDevice>, manager: Arc<RtlProcessManager>) -> Arc<Self> {
        let rtl_indices = manager.entry_indices();
        let direct_rtl = device
            .slot_infos()
            .iter()
            .any(|i| i.driver.eq_ignore_ascii_case("rtlsdr"))
            || !rtlsdr::library_path().is_empty();
        Arc::new(Self {
            device,
            manager,
            task: Mutex::new(None),
            closing: AtomicBool::new(false),
            rtl_indices: Mutex::new(rtl_indices),
            direct_rtl,
            extra_rsp: AtomicUsize::new(0),
            extra_fobos: AtomicUsize::new(0),
            extra_hackrf: AtomicUsize::new(0),
            extra_b200: AtomicUsize::new(0),
            missing: Mutex::new(HashMap::new()),
            replug_at: Mutex::new(HashMap::new()),
            scan_tick: AtomicUsize::new(0),
        })
    }

    /// Record which slots of `driver` are still expected this scan and
    /// return the ids absent on two consecutive scans (hot-unplugged or
    /// replaced devices) so they can be removed from the MultiDevice pool.
    fn stale_ids(&self, driver: &str, keep: &HashSet<String>) -> Vec<String> {
        let mut missing = self.missing.lock().unwrap_or_else(|e| e.into_inner());
        let mut remove = Vec::new();
        let slots = self.device.slot_infos();
        for info in &slots {
            if !info.driver.eq_ignore_ascii_case(driver) {
                continue;
            }
            if keep.contains(&info.id) {
                missing.remove(&info.id);
                continue;
            }
            let count = missing.entry(info.id.clone()).or_insert(0);
            *count += 1;
            if *count >= 2 {
                remove.push(info.id.clone());
            }
        }
        for id in &remove {
            missing.remove(id);
        }
        remove
    }

    /// A dongle that was unplugged and plugged back keeps its serial id; the
    /// old handle can stay in LIBUSB_ERROR_ACCESS / a dead stream.  Replace the
    /// device object with a fresh one once every few seconds while it is down.
    async fn maybe_recreate(&self, dev_id: &str) -> bool {
        let connected = self
            .device
            .slot_infos()
            .iter()
            .any(|i| i.id == dev_id && i.connected);
        if connected {
            return false;
        }
        let has_error = self
            .device
            .slot_errors()
            .iter()
            .any(|(id, err)| id == dev_id && !err.trim().is_empty());
        if !has_error {
            return false;
        }
        let now = Instant::now();
        {
            let mut map = self.replug_at.lock().unwrap_or_else(|e| e.into_inner());
            if let Some(prev) = map.get(dev_id) {
                if now.duration_since(*prev) < Duration::from_secs(4) {
                    return false;
                }
            }
            map.insert(dev_id.to_string(), now);
        }
        if self.device.remove_device(dev_id).await {
            eprintln!("[discovery] recreating disconnected SDR slot {dev_id}");
            true
        } else {
            false
        }
    }

    async fn remove_stale(&self, ids: Vec<String>) {
        for id in ids {
            if self.device.remove_device(&id).await {
                eprintln!("[discovery] removed stale SDR slot {id}");
            }
        }
    }

    /// Remove waiting placeholders of `driver` immediately.  A placeholder
    /// opens the first matching device without a serial filter; keeping it
    /// next to the real slot makes both handles fight for one USB receiver
    /// (the device connects and drops every few seconds).
    async fn remove_placeholders(&self, driver: &str, prefixes: &[&str]) {
        let ids: Vec<String> = self
            .device
            .slot_infos()
            .into_iter()
            .filter(|i| {
                i.driver.eq_ignore_ascii_case(driver)
                    && prefixes.iter().any(|p| i.id.starts_with(p))
            })
            .map(|i| i.id)
            .collect();
        for id in ids {
            if self.device.remove_device(&id).await {
                eprintln!("[discovery] removed waiting SDR slot {id}");
            }
        }
    }

    fn fresh_wait_id(
        &self,
        prefix: &str,
        counter: &AtomicUsize,
        ids: &mut HashSet<String>,
    ) -> String {
        loop {
            let n = counter.fetch_add(1, Ordering::SeqCst) + 1;
            let id = format!("{prefix}{n}");
            if ids.insert(id.clone()) {
                return id;
            }
        }
    }

    pub fn direct_rtl(&self) -> bool {
        self.direct_rtl
    }

    pub fn start(self: &Arc<Self>) {
        let mut guard = self.task.lock().unwrap_or_else(|e| e.into_inner());
        if guard.is_some() {
            return;
        }
        self.closing.store(false, Ordering::SeqCst);
        let watcher = self.clone();
        *guard = Some(tokio::spawn(async move {
            watcher.loop_task().await;
        }));
    }

    pub async fn close(&self) {
        self.closing.store(true, Ordering::SeqCst);
        let task = self.task.lock().unwrap_or_else(|e| e.into_inner()).take();
        if let Some(handle) = task {
            handle.abort();
            let _ = handle.await;
        }
        self.manager.close().await;
    }

    async fn loop_task(self: Arc<Self>) {
        while !self.closing.load(Ordering::SeqCst) {
            tokio::time::sleep(Duration::from_secs(2)).await;
            if self.closing.load(Ordering::SeqCst) {
                return;
            }
            if self.device.is_closed() && self.device.slot_count() > 0 {
                continue;
            }
            if let Err(e) = self.scan_once().await {
                eprintln!("[discovery] hot-plug scan failed: {e}");
            }
        }
    }

    pub async fn scan_once(self: &Arc<Self>) -> Result<(), String> {
        // Unknown USB enumeration must not be mistaken for "everything was
        // unplugged": skip this scan and keep the live slots untouched.
        let counts = tokio::task::spawn_blocking(enumerate_usb_counts)
            .await
            .unwrap_or(None);
        let Some((rtl_usb, rsp_usb, fobos_usb, hackrf_usb, b200_usb)) = counts else {
            return Ok(());
        };
        let cfg = config::global();

        let tick = self.scan_tick.fetch_add(1, Ordering::SeqCst);
        // --- RTL-SDR dongles: add new indices, remove missing ones --------
        if self.direct_rtl {
            let rtl_slots: Vec<crate::models::SdrInfo> = self
                .device
                .slot_infos()
                .into_iter()
                .filter(|i| i.driver.eq_ignore_ascii_case("rtlsdr"))
                .collect();
            let wanted = rtl_usb.min(MAX_RTL_DEVICES);
            let mut used: HashSet<usize> = HashSet::new();
            for info in &rtl_slots {
                if let Some(rest) = info.id.strip_prefix("rtlsdr") {
                    if let Ok(idx) = rest.parse::<usize>() {
                        used.insert(idx);
                    }
                }
            }
            let keep: HashSet<String> = (0..wanted).map(|i| format!("rtlsdr{i}")).collect();
            for index in 0..wanted {
                if used.contains(&index) {
                    continue;
                }
                let dev_id = format!("rtlsdr{index}");
                let dev = rtlsdr::RtlsdrDevice::new_with_options(
                    &dev_id,
                    index,
                    cfg.rtl_sample_rate,
                    super::rtl_gain_tenths(cfg),
                    super::rtl_ppm(),
                );
                if self.device.add_device(Arc::new(dev)).await {
                    used.insert(index);
                    eprintln!("[discovery] hot-added RTL-SDR (librtlsdr) #{index}");
                }
            }
            let stale = self.stale_ids("rtlsdr", &keep);
            self.remove_stale(stale).await;
        } else {
            let new_rtl = self.manager.sync_new(Some(rtl_usb)).await;
            for (host, port, index) in new_rtl {
                let inserted = {
                    let mut indices = self.rtl_indices.lock().unwrap_or_else(|e| e.into_inner());
                    if indices.contains(&index) {
                        false
                    } else {
                        indices.insert(index);
                        true
                    }
                };
                if !inserted {
                    continue;
                }
                let rtl = make_rtl_device(self.manager.clone(), &host, port, index);
                if self.device.add_device(rtl.clone()).await {
                    eprintln!("[discovery] hot-added RTL-SDR @ {host}:{port}");
                } else {
                    let _ = rtl.close().await;
                }
            }
        }

        self.scan_sdrplay_once(rsp_usb, tick).await;
        self.scan_fobos_once(fobos_usb, tick).await;
        self.scan_hackrf_once(hackrf_usb, tick).await;
        self.scan_b200_once(b200_usb, tick).await;
        Ok(())
    }

    async fn scan_sdrplay_once(self: &Arc<Self>, usb_count: usize, tick: usize) {
        let cfg = config::global();
        let is_placeholder = |id: &str| {
            id.starts_with("sdrplay-wait") || id.starts_with("sdrplay-extra")
        };
        let is_play_driver = |i: &crate::models::SdrInfo| i.driver.eq_ignore_ascii_case("sdrplay");
        let mut slots: Vec<crate::models::SdrInfo> = self
            .device
            .slot_infos()
            .into_iter()
            .filter(is_play_driver)
            .collect();
        if usb_count == 0 {
            let stale = self.stale_ids("sdrplay", &HashSet::new());
            self.remove_stale(stale).await;
            return;
        }
        if slots.iter().any(|i| is_placeholder(&i.id))
            && slots.iter().any(|i| !is_placeholder(&i.id))
        {
            self.remove_placeholders("sdrplay", &["sdrplay-wait", "sdrplay-extra"])
                .await;
            slots = self
                .device
                .slot_infos()
                .into_iter()
                .filter(is_play_driver)
                .collect();
        }
        // Never poke the SDRplay API while every receiver is already
        // streaming with the expected USB count: only reconcile when the
        // count changed, a placeholder is waiting, or a slot dropped out.
        let _ = tick;
        let any_wait = slots.iter().any(|i| is_placeholder(&i.id));
        let any_down = slots.iter().any(|i| !i.connected);
        let count_changed = slots.len() != usb_count;
        if !any_wait && !any_down && !count_changed {
            let keep: HashSet<String> = slots.iter().map(|i| i.id.clone()).collect();
            self.missing
                .lock()
                .unwrap_or_else(|e| e.into_inner())
                .retain(|k, _| !keep.contains(k));
            return;
        }
        let api_items = tokio::task::spawn_blocking(sdrplay::list_devices)
            .await
            .unwrap_or_default();
        let mut keep: HashSet<String> = HashSet::new();
        if !api_items.is_empty() {
            // Real serials are available: drop waiting placeholders at once.
            self.remove_placeholders("sdrplay", &["sdrplay-wait", "sdrplay-extra"])
                .await;
            let mut existing: HashSet<String> = self
                .device
                .slot_infos()
                .into_iter()
                .filter(|i| is_play_driver(i) && !is_placeholder(&i.id))
                .map(|i| i.id)
                .collect();
            for item in &api_items {
                let serial = item.serial.trim().to_string();
                if serial.is_empty() {
                    continue;
                }
                let dev_id = format!("sdrplay-{serial}");
                keep.insert(dev_id.clone());
                if existing.contains(&dev_id) {
                    continue;
                }
                let dev = sdrplay::SdrplayDevice::new_with_options(
                    &dev_id,
                    &serial,
                    cfg.sdrplay_sample_rate,
                    cfg.rtl_gain,
                    cfg.sdrplay_ppm,
                );
                if self.device.add_device(Arc::new(dev)).await {
                    existing.insert(dev_id);
                    eprintln!("[discovery] hot-added SDRplay RSP ({serial})");
                }
            }
        } else {
            // API list unavailable/busy: never prune live slots.
            keep.extend(slots.iter().map(|i| i.id.clone()));
        }
        // Add placeholders for receivers that are present on USB but not
        // accessible through the API yet.
        let mut ids: HashSet<String> = self
            .device
            .slot_infos()
            .into_iter()
            .filter(is_play_driver)
            .map(|i| i.id)
            .collect();
        let deficit = usb_count.saturating_sub(ids.len()).min(8);
        for _ in 0..deficit {
            let dev_id = self.fresh_wait_id("sdrplay-wait", &self.extra_rsp, &mut ids);
            let dev = sdrplay::SdrplayDevice::new_with_options(
                &dev_id,
                "",
                cfg.sdrplay_sample_rate,
                cfg.rtl_gain,
                cfg.sdrplay_ppm,
            );
            if self.device.add_device(Arc::new(dev)).await {
                keep.insert(dev_id);
                eprintln!("[discovery] hot-added SDRplay RSP (waiting for free RSP)");
            }
        }
        let stale = self.stale_ids("sdrplay", &keep);
        self.remove_stale(stale).await;
    }

    async fn scan_fobos_once(self: &Arc<Self>, usb_count: usize, tick: usize) {
        let cfg = config::global();
        let is_fobos_driver = |i: &crate::models::SdrInfo| i.driver.eq_ignore_ascii_case("fobos");
        let is_placeholder = |id: &str| id.starts_with("fobos-wait");
        let mut slots: Vec<crate::models::SdrInfo> = self
            .device
            .slot_infos()
            .into_iter()
            .filter(is_fobos_driver)
            .collect();
        if usb_count == 0 {
            let stale = self.stale_ids("fobos", &HashSet::new());
            self.remove_stale(stale).await;
            return;
        }
        if slots.iter().any(|i| is_placeholder(&i.id))
            && slots.iter().any(|i| !is_placeholder(&i.id))
        {
            self.remove_placeholders("fobos", &["fobos-wait"]).await;
            slots = self
                .device
                .slot_infos()
                .into_iter()
                .filter(is_fobos_driver)
                .collect();
        }
        // Enumerating libusb while Fobos is streaming can drop the stream;
        // only reconcile when the count changed, a placeholder waits, or a
        // slot dropped out.
        let _ = tick;
        let any_wait = slots.iter().any(|i| is_placeholder(&i.id));
        let any_down = slots.iter().any(|i| !i.connected);
        let count_changed = slots.len() != usb_count;
        if !any_wait && !any_down && !count_changed {
            let keep: HashSet<String> = slots.iter().map(|i| i.id.clone()).collect();
            self.missing
                .lock()
                .unwrap_or_else(|e| e.into_inner())
                .retain(|k, _| !keep.contains(k));
            return;
        }
        let items = tokio::task::spawn_blocking(fobos::list_devices)
            .await
            .unwrap_or_default();
        let mut keep: HashSet<String> = HashSet::new();
        if !items.is_empty() {
            self.remove_placeholders("fobos", &["fobos-wait"]).await;
            let mut existing: HashSet<String> = self
                .device
                .slot_infos()
                .into_iter()
                .filter(|i| is_fobos_driver(i) && !is_placeholder(&i.id))
                .map(|i| i.id)
                .collect();
            for item in &items {
                let serial = item.serial.trim().to_string();
                if serial.is_empty() {
                    continue;
                }
                let dev_id = format!("fobos-{serial}");
                keep.insert(dev_id.clone());
                if existing.contains(&dev_id) {
                    if !self.maybe_recreate(&dev_id).await {
                        continue;
                    }
                    existing.remove(&dev_id);
                }
                let dev = fobos::FobosDevice::new_with_id(&dev_id, &serial, cfg.fobos_sample_rate);
                if self.device.add_device(Arc::new(dev)).await {
                    existing.insert(dev_id);
                    eprintln!("[discovery] hot-added Fobos SDR ({serial})");
                }
            }
        } else {
            keep.extend(slots.iter().map(|i| i.id.clone()));
            let down: Vec<String> = slots
                .iter()
                .filter(|i| !is_placeholder(&i.id) && !i.connected)
                .map(|i| i.id.clone())
                .collect();
            for id in down {
                if self.maybe_recreate(&id).await {
                    keep.remove(&id);
                }
            }
        }
        let mut ids: HashSet<String> = self
            .device
            .slot_infos()
            .into_iter()
            .filter(is_fobos_driver)
            .map(|i| i.id)
            .collect();
        let deficit = usb_count.saturating_sub(ids.len()).min(8);
        for _ in 0..deficit {
            let dev_id = self.fresh_wait_id("fobos-wait", &self.extra_fobos, &mut ids);
            let dev = fobos::FobosDevice::new_with_id(&dev_id, "", cfg.fobos_sample_rate);
            if self.device.add_device(Arc::new(dev)).await {
                keep.insert(dev_id);
                eprintln!("[discovery] hot-added Fobos SDR (waiting for USB access)");
            }
        }
        let stale = self.stale_ids("fobos", &keep);
        self.remove_stale(stale).await;
    }

    async fn scan_hackrf_once(self: &Arc<Self>, usb_count: usize, _tick: usize) {
        let cfg = config::global();
        let is_hackrf_driver = |i: &crate::models::SdrInfo| i.driver.eq_ignore_ascii_case("hackrf");
        let is_placeholder = |id: &str| id.starts_with("hackrf-wait");
        let mut slots: Vec<crate::models::SdrInfo> = self
            .device
            .slot_infos()
            .into_iter()
            .filter(is_hackrf_driver)
            .collect();
        if usb_count == 0 {
            let stale = self.stale_ids("hackrf", &HashSet::new());
            self.remove_stale(stale).await;
            return;
        }
        if slots.iter().any(|i| is_placeholder(&i.id))
            && slots.iter().any(|i| !is_placeholder(&i.id))
        {
            self.remove_placeholders("hackrf", &["hackrf-wait"]).await;
            slots = self
                .device
                .slot_infos()
                .into_iter()
                .filter(is_hackrf_driver)
                .collect();
        }
        // libhackrf device enumeration while the receiver is streaming can
        // break the active USB transfers (Windows resets the device).  Only
        // enumerate when the USB count changed, a placeholder waits, or a
        // slot disconnected; a stable streaming receiver is left alone.
        let any_wait = slots.iter().any(|i| is_placeholder(&i.id));
        let any_down = slots.iter().any(|i| !i.connected);
        let count_changed = slots.len() != usb_count;
        if !any_wait && !any_down && !count_changed {
            let keep: HashSet<String> = slots.iter().map(|i| i.id.clone()).collect();
            self.missing
                .lock()
                .unwrap_or_else(|e| e.into_inner())
                .retain(|k, _| !keep.contains(k));
            return;
        }
        let items = tokio::task::spawn_blocking(hackrf::list_devices)
            .await
            .unwrap_or_default();
        let mut keep: HashSet<String> = HashSet::new();
        if !items.is_empty() {
            // Drop waiting placeholders right away; otherwise a placeholder
            // with an empty serial filter and the new serial-specific slot
            // open the same receiver and make it connect/disconnect in a loop.
            self.remove_placeholders("hackrf", &["hackrf-wait"]).await;
            let mut existing: HashSet<String> = self
                .device
                .slot_infos()
                .into_iter()
                .filter(|i| is_hackrf_driver(i) && !is_placeholder(&i.id))
                .map(|i| i.id)
                .collect();
            for item in &items {
                let serial = item.serial.trim().to_string();
                let dev_id = if !serial.is_empty() {
                    format!("hackrf-{serial}")
                } else {
                    format!("hackrf-{}", item.index)
                };
                keep.insert(dev_id.clone());
                if existing.contains(&dev_id) {
                    if !self.maybe_recreate(&dev_id).await {
                        continue;
                    }
                    existing.remove(&dev_id);
                }
                let dev = hackrf::HackrfDevice::with_options(
                    &serial,
                    cfg.hackrf_sample_rate,
                    &dev_id,
                    cfg.rtl_gain,
                );
                if self.device.add_device(Arc::new(dev)).await {
                    existing.insert(dev_id);
                    eprintln!("[discovery] hot-added HackRF One");
                }
            }
        } else {
            keep.extend(slots.iter().map(|i| i.id.clone()));
            let down: Vec<String> = slots
                .iter()
                .filter(|i| !is_placeholder(&i.id) && !i.connected)
                .map(|i| i.id.clone())
                .collect();
            for id in down {
                if self.maybe_recreate(&id).await {
                    keep.remove(&id);
                }
            }
        }
        let mut ids: HashSet<String> = self
            .device
            .slot_infos()
            .into_iter()
            .filter(is_hackrf_driver)
            .map(|i| i.id)
            .collect();
        let deficit = usb_count.saturating_sub(ids.len()).min(8);
        for _ in 0..deficit {
            let dev_id = self.fresh_wait_id("hackrf-wait", &self.extra_hackrf, &mut ids);
            let dev = hackrf::HackrfDevice::with_options(
                "",
                cfg.hackrf_sample_rate,
                &dev_id,
                cfg.rtl_gain,
            );
            if self.device.add_device(Arc::new(dev)).await {
                keep.insert(dev_id);
                eprintln!("[discovery] hot-added HackRF One (waiting for USB access)");
            }
        }
        let stale = self.stale_ids("hackrf", &keep);
        self.remove_stale(stale).await;
    }

    async fn scan_b200_once(self: &Arc<Self>, usb_count: usize, _tick: usize) {
        let cfg = config::global();
        let is_b200_driver = |i: &crate::models::SdrInfo| i.driver.eq_ignore_ascii_case("b200");
        let is_placeholder = |id: &str| id.starts_with("b200-wait");
        let slots: Vec<crate::models::SdrInfo> = self
            .device
            .slot_infos()
            .into_iter()
            .filter(is_b200_driver)
            .collect();
        let live: HashMap<String, bool> = self
            .device
            .slot_connected_states()
            .into_iter()
            .collect();
        let states: Vec<(bool, bool)> = slots
            .iter()
            .map(|i| {
                (
                    is_placeholder(&i.id),
                    live.get(&i.id).copied().unwrap_or(i.connected),
                )
            })
            .collect();
        match b200_scan_action(usb_count, &states) {
            B200ScanAction::LeaveAsIs => {
                if slots.iter().all(|i| !is_placeholder(&i.id)) {
                    let mut missing = self.missing.lock().unwrap_or_else(|e| e.into_inner());
                    for info in &slots {
                        missing.remove(&info.id);
                    }
                }
                return;
            }
            B200ScanAction::KeepConnectedPlaceholder => return,
            B200ScanAction::RemoveConnectedPlaceholders => {
                self.remove_placeholders("b200", &["b200-wait"]).await;
                return;
            }
            B200ScanAction::DiscoverInitial => {
                // No B200 slot yet.  UHD enumeration is authoritative; one
                // stable placeholder is used only while UHD cannot see the
                // receiver (firmware/FPGA load) or enumeration returns none.
                let items = rtltcp::list_b200_devices().await;
                let mut seen: HashSet<String> = HashSet::new();
                let mut added_any = false;
                for item in &items {
                    let serial = item.serial.trim().to_string();
                    let dev_id = if !serial.is_empty() {
                        format!("b200-{serial}")
                    } else {
                        format!("b200-{}", item.index)
                    };
                    if !seen.insert(dev_id.clone()) {
                        continue;
                    }
                    let dev = rtltcp::B200Device::with_options(
                        &serial,
                        cfg.b200_sample_rate,
                        &dev_id,
                        cfg.rtl_gain,
                        &cfg.b200_antenna,
                        &config::b200_effective_args(cfg),
                    );
                    if self.device.add_device(Arc::new(dev)).await {
                        added_any = true;
                        eprintln!("[discovery] hot-added USRP B200mini");
                    }
                }
                if !added_any && items.is_empty() {
                    let dev_id = self.fresh_wait_id("b200-wait", &self.extra_b200, &mut seen);
                    let dev = rtltcp::B200Device::with_options(
                        "",
                        cfg.b200_sample_rate,
                        &dev_id,
                        cfg.rtl_gain,
                        &cfg.b200_antenna,
                        &config::b200_effective_args(cfg),
                    );
                    if self.device.add_device(Arc::new(dev)).await {
                        eprintln!("[discovery] hot-added USRP B200mini (waiting for UHD access)");
                    }
                }
                return;
            }
            B200ScanAction::EnumerateForNewReal => {
                // All real slots connected, USB count is higher (Windows PnP
                // may over-count after replug).  Only add serials UHD actually
                // reports as new; never create a competing placeholder.
                let mut seen: HashSet<String> = slots
                    .iter()
                    .filter(|i| !is_placeholder(&i.id))
                    .map(|i| i.id.clone())
                    .collect();
                let items = rtltcp::list_b200_devices().await;
                for item in &items {
                    let serial = item.serial.trim().to_string();
                    let dev_id = if !serial.is_empty() {
                        format!("b200-{serial}")
                    } else {
                        format!("b200-{}", item.index)
                    };
                    if !seen.insert(dev_id.clone()) {
                        continue;
                    }
                    let dev = rtltcp::B200Device::with_options(
                        &serial,
                        cfg.b200_sample_rate,
                        &dev_id,
                        cfg.rtl_gain,
                        &cfg.b200_antenna,
                        &config::b200_effective_args(cfg),
                    );
                    if self.device.add_device(Arc::new(dev)).await {
                        eprintln!("[discovery] hot-added USRP B200mini");
                    }
                }
            }
        }
    }

}

// ---------------------------------------------------------------------------
// AndroidEndpointWatcher: reconcile slots with rtl_endpoints.txt
// ---------------------------------------------------------------------------
pub struct AndroidEndpointWatcher {
    device: Arc<MultiDevice>,
    path: PathBuf,
    task: Mutex<Option<JoinHandle<()>>>,
    closing: AtomicBool,
    endpoints: Mutex<HashMap<String, String>>,
}

impl AndroidEndpointWatcher {
    pub fn new(device: Arc<MultiDevice>, endpoint_file: PathBuf) -> Arc<Self> {
        let mut endpoints = HashMap::new();
        for (dev_id, key) in device.slot_rtl_endpoints() {
            endpoints.insert(key, dev_id);
        }
        Self::new_with_map(device, endpoint_file, endpoints)
    }

    pub fn new_with_map(
        device: Arc<MultiDevice>,
        endpoint_file: PathBuf,
        endpoints: HashMap<String, String>,
    ) -> Arc<Self> {
        Arc::new(Self {
            device,
            path: endpoint_file,
            task: Mutex::new(None),
            closing: AtomicBool::new(false),
            endpoints: Mutex::new(endpoints),
        })
    }

    pub fn start(self: &Arc<Self>) {
        if self.path.as_os_str().is_empty() {
            return;
        }
        let mut guard = self.task.lock().unwrap_or_else(|e| e.into_inner());
        if guard.is_some() {
            return;
        }
        self.closing.store(false, Ordering::SeqCst);
        let watcher = self.clone();
        *guard = Some(tokio::spawn(async move {
            watcher.loop_task().await;
        }));
    }

    pub async fn close(&self) {
        self.closing.store(true, Ordering::SeqCst);
        let task = self.task.lock().unwrap_or_else(|e| e.into_inner()).take();
        if let Some(handle) = task {
            handle.abort();
            let _ = handle.await;
        }
    }

    async fn loop_task(self: Arc<Self>) {
        while !self.closing.load(Ordering::SeqCst) {
            tokio::time::sleep(Duration::from_secs(1)).await;
            if self.closing.load(Ordering::SeqCst) {
                return;
            }
            if let Err(e) = self.sync_once().await {
                eprintln!("[discovery] android endpoint reconcile failed: {e}");
            }
        }
    }

    pub async fn sync_once(&self) -> Result<(), String> {
        let Some(endpoints) = read_android_endpoints_file(&self.path) else {
            return Ok(());
        };
        let wanted: HashMap<String, AndroidEndpoint> = endpoints
            .into_iter()
            .map(|ep| (ep.key(), ep))
            .collect();
        {
            let current = self.endpoints.lock().unwrap_or_else(|e| e.into_inner());
            if current.len() == wanted.len() && current.keys().all(|k| wanted.contains_key(k)) {
                return Ok(());
            }
        }
        // Remove receivers no longer listed.
        let removals: Vec<(String, String)> = {
            let current = self.endpoints.lock().unwrap_or_else(|e| e.into_inner());
            current
                .iter()
                .filter(|(key, _)| !wanted.contains_key(*key))
                .map(|(k, v)| (k.clone(), v.clone()))
                .collect()
        };
        for (key, dev_id) in removals {
            self.endpoints
                .lock()
                .unwrap_or_else(|e| e.into_inner())
                .remove(&key);
            if dev_id.is_empty() {
                continue;
            }
            let still_present = self
                .device
                .slot_infos()
                .iter()
                .any(|i| i.id == dev_id);
            if still_present {
                let _ = self.device.remove_device(&dev_id).await;
                eprintln!("[discovery] removed receiver endpoint {key}");
            }
        }
        // Add newly attached receivers.
        let cfg = config::global();
        for (key, ep) in wanted {
            let already = self
                .endpoints
                .lock()
                .unwrap_or_else(|e| e.into_inner())
                .contains_key(&key);
            if already {
                continue;
            }
            match make_android_endpoint_device(&ep, cfg) {
                Some(dev) => {
                    let dev_id = dev.info().id;
                    if self.device.add_device(dev.clone()).await {
                        self.endpoints
                            .lock()
                            .unwrap_or_else(|e| e.into_inner())
                            .insert(key.clone(), dev_id);
                        eprintln!("[discovery] hot-added {} endpoint {key}", ep.kind);
                    } else {
                        let _ = dev.close().await;
                    }
                }
                None => {
                    self.endpoints
                        .lock()
                        .unwrap_or_else(|e| e.into_inner())
                        .insert(key, String::new());
                }
            }
        }
        Ok(())
    }
}

// ---------------------------------------------------------------------------
// Lifecycle handle for background discovery tasks
// ---------------------------------------------------------------------------
pub struct DiscoveryHandle {
    auto: Option<Arc<AutoDiscovery>>,
    android: Option<Arc<AndroidEndpointWatcher>>,
    manager: Option<Arc<RtlProcessManager>>,
}

impl DiscoveryHandle {
    pub async fn close(&self) {
        if let Some(a) = &self.auto {
            a.close().await;
        }
        if let Some(x) = &self.android {
            x.close().await;
        }
        if let Some(m) = &self.manager {
            m.close().await;
        }
    }
}

// ---------------------------------------------------------------------------
// Factories
// ---------------------------------------------------------------------------
fn make_rtl_device(
    manager: Arc<RtlProcessManager>,
    host: &str,
    port: u16,
    index: usize,
) -> Arc<rtltcp::RtltcpDevice> {
    let cfg = config::global();
    let rtl = Arc::new(rtltcp::RtltcpDevice::new(
        host,
        port,
        &format!("rtl{index}"),
        cfg.rtl_sample_rate,
        super::rtl_gain_tenths(cfg),
        0,
    ));
    let manager_cb = manager.clone();
    rtl.set_restart_source(move || {
        if manager_cb.closing.load(Ordering::SeqCst) {
            return;
        }
        if let Ok(handle) = tokio::runtime::Handle::try_current() {
            let mgr = manager_cb.clone();
            handle.spawn(async move {
                mgr.restart_index(index).await;
            });
        }
    });
    rtl
}

fn make_android_endpoint_device(
    ep: &AndroidEndpoint,
    cfg: &config::Config,
) -> Option<Arc<dyn SdrDevice>> {
    match ep.kind.as_str() {
        "fobos" => Some(Arc::new(fobos::FobosDevice::new_with_id(
            &format!("fobos-{}", ep.port),
            "",
            cfg.fobos_sample_rate,
        ))),
        "hackrf" => Some(Arc::new(hackrf::HackrfDevice::with_options(
            "",
            cfg.hackrf_sample_rate,
            &format!("hackrf-{}", ep.port),
            cfg.rtl_gain,
        ))),
        "b200" => {
            let args = config::b200_effective_args(cfg);
            Some(Arc::new(rtltcp::B200Device::with_bridge(
                &ep.host,
                ep.port,
                &format!("b200-{}", ep.port),
                cfg.b200_sample_rate,
                cfg.rtl_gain,
                &cfg.b200_antenna,
                &args,
            )))
        }
        "sdrplay" => {
            eprintln!(
                "[discovery] SDRplay bridge endpoint {} is handled by the Python core; Rust core skips it",
                ep.key()
            );
            None
        }
        _ => Some(Arc::new(rtltcp::RtltcpDevice::new(
            &ep.host,
            ep.port,
            &format!("rtl{}", ep.port),
            cfg.rtl_sample_rate,
            super::rtl_gain_tenths(cfg),
            super::rtl_ppm(),
        ))),
    }
}

fn build_android_endpoints(
    endpoints: &[AndroidEndpoint],
    endpoint_file: &str,
) -> (Arc<dyn SdrDevice>, Option<Arc<DiscoveryHandle>>) {
    let cfg = config::global();
    let mut eps: Vec<AndroidEndpoint> = endpoints.to_vec();
    if eps.is_empty() {
        eps.push(AndroidEndpoint {
            kind: "rtltcp".to_string(),
            host: cfg.rtl_tcp_host.clone(),
            port: cfg.rtl_tcp_port,
        });
    }
    let mut devices: Vec<Arc<dyn SdrDevice>> = Vec::new();
    let mut initial_map: HashMap<String, String> = HashMap::new();
    for ep in &eps {
        match make_android_endpoint_device(ep, cfg) {
            Some(dev) => {
                initial_map.insert(ep.key(), dev.info().id);
                devices.push(dev);
            }
            None => {
                initial_map.insert(ep.key(), String::new());
            }
        }
    }
    if devices.is_empty() {
        let ep = AndroidEndpoint {
            kind: "rtltcp".to_string(),
            host: cfg.rtl_tcp_host.clone(),
            port: cfg.rtl_tcp_port,
        };
        if let Some(dev) = make_android_endpoint_device(&ep, cfg) {
            initial_map.insert(ep.key(), dev.info().id);
            devices.push(dev);
        }
    }
    let multi = Arc::new(MultiDevice::new(devices));
    let mut android = None;
    if !endpoint_file.is_empty() {
        let watcher = AndroidEndpointWatcher::new_with_map(
            multi.clone(),
            PathBuf::from(endpoint_file),
            initial_map,
        );
        watcher.start();
        android = Some(watcher);
    }
    eprintln!(
        "[discovery] using {} Android receiver endpoint(s): {}",
        eps.len(),
        eps.iter()
            .map(|ep| format!("{}@{}:{}", ep.kind, ep.host, ep.port))
            .collect::<Vec<_>>()
            .join(", ")
    );
    let handle = DiscoveryHandle {
        auto: None,
        android,
        manager: None,
    };
    (multi as Arc<dyn SdrDevice>, Some(Arc::new(handle)))
}

async fn build_auto() -> (Arc<dyn SdrDevice>, Option<Arc<DiscoveryHandle>>) {
    let cfg = config::global();
    let manager = RtlProcessManager::new();
    let mut candidates: Vec<Arc<dyn SdrDevice>> = Vec::new();
    let direct_count = tokio::task::spawn_blocking(rtlsdr::device_count)
        .await
        .unwrap_or(0);
    if direct_count > 0 {
        for index in 0..direct_count.min(MAX_RTL_DEVICES) {
            let dev_id = format!("rtlsdr{index}");
            let dev = rtlsdr::RtlsdrDevice::new_with_options(
                &dev_id,
                index,
                cfg.rtl_sample_rate,
                super::rtl_gain_tenths(cfg),
                super::rtl_ppm(),
            );
            candidates.push(Arc::new(dev));
        }
        eprintln!(
            "[discovery] auto: using librtlsdr directly for {direct_count} RTL-SDR dongle(s)"
        );
    } else {
        let endpoints = manager.start().await;
        for (host, port, index) in endpoints {
            candidates.push(make_rtl_device(manager.clone(), &host, port, index));
        }
    }

    // SDRplay RSP receivers (API + PnP count for busy/unavailable ones).
    let api_items = tokio::task::spawn_blocking(sdrplay::list_devices)
        .await
        .unwrap_or_default();
    for item in &api_items {
        let serial = item.serial.trim().to_string();
        let dev_id = if !serial.is_empty() {
            format!("sdrplay-{serial}")
        } else {
            format!("sdrplay-{}", item.index)
        };
        let dev = sdrplay::SdrplayDevice::new_with_options(
            &dev_id,
            &serial,
            cfg.sdrplay_sample_rate,
            cfg.rtl_gain,
            cfg.sdrplay_ppm,
        );
        candidates.push(Arc::new(dev));
    }
    let sdrplay_usb = tokio::task::spawn_blocking(enumerate_sdrplay_count)
        .await
        .unwrap_or(0);
    let missing_rsp = sdrplay_usb.saturating_sub(api_items.len());
    for i in 0..missing_rsp.min(8) {
        let dev = sdrplay::SdrplayDevice::new_with_options(
            &format!("sdrplay-wait{i}"),
            "",
            cfg.sdrplay_sample_rate,
            cfg.rtl_gain,
            cfg.sdrplay_ppm,
        );
        candidates.push(Arc::new(dev));
    }
    if missing_rsp > 0 {
        eprintln!(
            "[discovery] auto: detected {sdrplay_usb} SDRplay RSP ({missing_rsp} busy/unavailable, will keep retrying)"
        );
    }

    // Fobos SDR receivers.
    let fobos_items = tokio::task::spawn_blocking(fobos::list_devices)
        .await
        .unwrap_or_default();
    for item in &fobos_items {
        let serial = item.serial.trim().to_string();
        let dev_id = if !serial.is_empty() {
            format!("fobos-{serial}")
        } else {
            format!("fobos-{}", item.index)
        };
        let dev = fobos::FobosDevice::new_with_id(&dev_id, &serial, cfg.fobos_sample_rate);
        candidates.push(Arc::new(dev));
    }
    let fobos_usb = tokio::task::spawn_blocking(enumerate_fobos_count)
        .await
        .unwrap_or(0);
    let missing_fobos = fobos_usb.saturating_sub(fobos_items.len());
    for i in 0..missing_fobos.min(8) {
        let dev = fobos::FobosDevice::new_with_id(&format!("fobos-wait{i}"), "", cfg.fobos_sample_rate);
        candidates.push(Arc::new(dev));
    }
    if missing_fobos > 0 {
        eprintln!(
            "[discovery] auto: detected {fobos_usb} Fobos SDR ({missing_fobos} unavailable in libusb, will keep retrying)"
        );
    }

    // HackRF One receivers.
    let hackrf_items = tokio::task::spawn_blocking(hackrf::list_devices)
        .await
        .unwrap_or_default();
    for item in &hackrf_items {
        let serial = item.serial.trim().to_string();
        let dev_id = if !serial.is_empty() {
            format!("hackrf-{serial}")
        } else {
            format!("hackrf-{}", item.index)
        };
        let dev = hackrf::HackrfDevice::with_options(
            &serial,
            cfg.hackrf_sample_rate,
            &dev_id,
            cfg.rtl_gain,
        );
        candidates.push(Arc::new(dev));
    }
    let hackrf_usb = tokio::task::spawn_blocking(enumerate_hackrf_count)
        .await
        .unwrap_or(0);
    let missing_hackrf = hackrf_usb.saturating_sub(hackrf_items.len());
    for i in 0..missing_hackrf.min(8) {
        let dev = hackrf::HackrfDevice::with_options(
            "",
            cfg.hackrf_sample_rate,
            &format!("hackrf-wait{i}"),
            cfg.rtl_gain,
        );
        candidates.push(Arc::new(dev));
    }
    if missing_hackrf > 0 {
        eprintln!(
            "[discovery] auto: detected {hackrf_usb} HackRF ({missing_hackrf} unavailable in libusb, will keep retrying)"
        );
    }

    // Ettus/NI USRP B200mini via the in-process UHD module.
    let b200_items = rtltcp::list_b200_devices().await;
    let mut b200_seen: HashSet<String> = HashSet::new();
    for item in &b200_items {
        let serial = item.serial.trim().to_string();
        let dev_id = if !serial.is_empty() {
            format!("b200-{serial}")
        } else {
            format!("b200-{}", item.index)
        };
        if !b200_seen.insert(dev_id.clone()) {
            continue;
        }
        let dev = rtltcp::B200Device::with_options(
            &serial,
            cfg.b200_sample_rate,
            &dev_id,
            cfg.rtl_gain,
            &cfg.b200_antenna,
            &config::b200_effective_args(cfg),
        );
        candidates.push(Arc::new(dev));
    }
    let b200_usb = tokio::task::spawn_blocking(enumerate_b200_count)
        .await
        .unwrap_or(0);
    // Only use a placeholder when UHD sees no real B200 at all.  Windows PnP
    // can report an extra/stale entry right after a replug; adding a
    // placeholder next to a real slot makes both handles fight for the same
    // USB receiver (connect/drop loop).
    if b200_items.is_empty() && b200_usb > 0 {
        let dev = rtltcp::B200Device::with_options(
            "",
            cfg.b200_sample_rate,
            "b200-wait0",
            cfg.rtl_gain,
            &cfg.b200_antenna,
            &config::b200_effective_args(cfg),
        );
        candidates.push(Arc::new(dev));
        eprintln!(
            "[discovery] auto: detected {b200_usb} USRP B200-family (not enumerated by UHD, will keep retrying)"
        );
    }

    if candidates.is_empty() {
        // Wait for a receiver instead of falling back to the demo mock: the
        // watcher hot-adds the first dongle plugged in later (HackRF, RTL-SDR,
        // Fobos, SDRplay) and the engine opens it without a restart.
        eprintln!("[discovery] auto: no SDR hardware found yet; waiting for hot-plug");
    } else {
        eprintln!(
            "[discovery] auto: detected {} receiver(s): {}",
            candidates.len(),
            candidates
                .iter()
                .map(|d| {
                    let i = d.info();
                    format!("{} [{}]", i.name, i.driver)
                })
                .collect::<Vec<_>>()
                .join(", ")
        );
    }
    let multi = Arc::new(MultiDevice::new(candidates));
    let watcher = AutoDiscovery::new(multi.clone(), manager.clone());
    watcher.start();
    let handle = DiscoveryHandle {
        auto: Some(watcher),
        android: None,
        manager: Some(manager),
    };
    (multi as Arc<dyn SdrDevice>, Some(Arc::new(handle)))
}

/// Build the active receiver (single device, multi-receiver panorama or the
/// auto-discovered set) and the background discovery handle to close on exit.
pub async fn create_devices(
    kind: Option<&str>,
) -> (Arc<dyn SdrDevice>, String, Option<Arc<DiscoveryHandle>>) {
    let cfg = config::global();
    let backend = kind
        .map(|s| s.trim().to_lowercase())
        .unwrap_or_else(|| cfg.backend.clone());
    let backend = if backend.is_empty() { "auto".to_string() } else { backend };
    match backend.as_str() {
        "mock" | "demo" | "emulator" => {
            eprintln!("[discovery] using mock SDR backend");
            let dev = mock::MockDevice::new("mock0");
            if let Some(g) = cfg.rtl_gain {
                let _ = dev.set_gain(Some(g)).await;
            }
            let driver = dev.info().driver;
            (Arc::new(dev), driver, None)
        }
        "sdrplay" => {
            let dev = sdrplay::SdrplayDevice::new_with_options(
                "sdrplay0",
                "",
                cfg.sdrplay_sample_rate,
                cfg.rtl_gain,
                cfg.sdrplay_ppm,
            );
            let driver = dev.info().driver;
            (Arc::new(dev), driver, None)
        }
        "fobos" => {
            let dev = fobos::FobosDevice::new(&cfg.fobos_serial, cfg.fobos_sample_rate);
            let driver = dev.info().driver;
            (Arc::new(dev), driver, None)
        }
        "hackrf" => {
            let dev = hackrf::HackrfDevice::new(&cfg.hackrf_serial, cfg.hackrf_sample_rate);
            let driver = dev.info().driver;
            (Arc::new(dev), driver, None)
        }
        "b200" | "uhd" => {
            let dev = rtltcp::B200Device::with_options(
                &cfg.b200_serial,
                cfg.b200_sample_rate,
                "b2000",
                cfg.rtl_gain,
                &cfg.b200_antenna,
                &config::b200_effective_args(cfg),
            );
            let driver = dev.info().driver;
            (Arc::new(dev), driver, None)
        }
        "rtlsdr" => {
            let dev = rtlsdr::RtlsdrDevice::new(
                0,
                cfg.rtl_sample_rate,
                super::rtl_gain_tenths(cfg),
                super::rtl_ppm(),
            );
            let driver = dev.info().driver;
            (Arc::new(dev), driver, None)
        }
        "rtltcp" => {
            let endpoint_file = cfg.rtl_tcp_endpoints_file.clone();
            let file_endpoints = if endpoint_file.is_empty() {
                Vec::new()
            } else {
                read_android_endpoints_file(Path::new(&endpoint_file)).unwrap_or_default()
            };
            let mut endpoints = if !file_endpoints.is_empty() {
                file_endpoints
            } else {
                parse_android_endpoints(&cfg.rtl_tcp_endpoints)
            };
            if endpoints.is_empty() {
                endpoints.push(AndroidEndpoint {
                    kind: "rtltcp".to_string(),
                    host: cfg.rtl_tcp_host.clone(),
                    port: cfg.rtl_tcp_port,
                });
            }
            let (device, handle) = build_android_endpoints(&endpoints, &endpoint_file);
            let driver = device.info().driver;
            (device, driver, handle)
        }
        _ => {
            let (device, handle) = build_auto().await;
            let driver = device.info().driver;
            (device, driver, handle)
        }
    }
}

#[cfg(test)]
mod b200_scan_tests {
    use super::{b200_scan_action, B200ScanAction};

    #[test]
    fn replug_pnp_overcount_never_adds_placeholder_next_to_real_slot() {
        // One real, connected B200; Windows PnP can briefly report 2 devices.
        assert_eq!(
            b200_scan_action(2, &[(false, true)]),
            B200ScanAction::EnumerateForNewReal
        );
        assert_eq!(
            b200_scan_action(1, &[(false, true)]),
            B200ScanAction::LeaveAsIs
        );
    }

    #[test]
    fn opening_or_reconnecting_slot_is_never_touched() {
        // Waiting slot still loading firmware/FPGA: do not delete/recreate it.
        assert_eq!(
            b200_scan_action(2, &[(true, false)]),
            B200ScanAction::LeaveAsIs
        );
        // Real slot reconnecting while phantom placeholder exists: leave both.
        assert_eq!(
            b200_scan_action(2, &[(false, false), (true, true)]),
            B200ScanAction::LeaveAsIs
        );
    }

    #[test]
    fn connected_placeholder_is_stable_and_duplicate_is_removed() {
        assert_eq!(
            b200_scan_action(1, &[(true, true)]),
            B200ScanAction::KeepConnectedPlaceholder
        );
        assert_eq!(
            b200_scan_action(2, &[(false, true), (true, true)]),
            B200ScanAction::RemoveConnectedPlaceholders
        );
    }

    #[test]
    fn no_slots_and_no_usb_do_nothing_or_initial_discovery() {
        assert_eq!(b200_scan_action(0, &[]), B200ScanAction::LeaveAsIs);
        assert_eq!(
            b200_scan_action(1, &[]),
            B200ScanAction::DiscoverInitial
        );
        assert_eq!(
            b200_scan_action(0, &[(false, true)]),
            B200ScanAction::LeaveAsIs
        );
    }
}

#[cfg(test)]
mod android_endpoint_tests {
    use super::{parse_android_endpoints, AndroidEndpoint};

    #[test]
    fn parses_typed_android_endpoints() {
        let raw = "rtl 127.0.0.1:1234\nb200 127.0.0.1:1236 # UHD\nsdrplay 127.0.0.1:1238\n1234\n";
        let eps = parse_android_endpoints(raw);
        assert_eq!(
            eps,
            vec![
                AndroidEndpoint { kind: "rtltcp".into(), host: "127.0.0.1".into(), port: 1234 },
                AndroidEndpoint { kind: "b200".into(), host: "127.0.0.1".into(), port: 1236 },
                AndroidEndpoint { kind: "sdrplay".into(), host: "127.0.0.1".into(), port: 1238 },
            ]
        );
    }

    #[test]
    fn deduplicates_endpoints_by_kind_and_port() {
        let raw = "b200 127.0.0.1:1236\nuhd 127.0.0.1:1236\nrtl 127.0.0.1:1236\n";
        let eps = parse_android_endpoints(raw);
        assert_eq!(eps.len(), 2);
        assert_eq!(eps[0].key(), "b200:127.0.0.1:1236");
        assert_eq!(eps[1].key(), "rtltcp:127.0.0.1:1236");
    }
}
