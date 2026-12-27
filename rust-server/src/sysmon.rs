// SPDX-License-Identifier: GPL-3.0-or-later
//! Host and per-process resource monitor (port of app/sysmon.py).
//!
//! Snapshots are serialized by a process-wide mutex and rates come from deltas
//! between two consecutive samples.  The first call records a baseline, waits
//! ~200 ms and then computes, so even the first response has meaningful rates.
//!
//! Windows uses raw Win32 FFI (kernel32 + iphlpapi); Linux/Android parse
//! /proc.  The server's own network traffic is fed in by the WebSocket handler
//! (`add_tx` / `add_rx`) and reported for the current process pid only; other
//! processes report `null` because portable per-process byte counters do not
//! exist.

use serde_json::{json, Value};
use std::collections::HashMap;
use std::sync::atomic::{AtomicU64, Ordering};
use std::sync::{Mutex, OnceLock};
use std::time::{Duration, Instant};

const MB: f64 = 1_000_000.0; // 10^6 bytes, matching the API contract for disk MB/s
const WARMUP: Duration = Duration::from_millis(200);

static TRAFFIC_RX: AtomicU64 = AtomicU64::new(0);
static TRAFFIC_TX: AtomicU64 = AtomicU64::new(0);

/// Count bytes received from clients (incoming WS text/binary frames).
#[inline]
pub fn add_rx(bytes: usize) {
    if bytes > 0 {
        TRAFFIC_RX.fetch_add(bytes as u64, Ordering::Relaxed);
    }
}

/// Count bytes sent to clients (outgoing WS text/binary frames).
#[inline]
pub fn add_tx(bytes: usize) {
    if bytes > 0 {
        TRAFFIC_TX.fetch_add(bytes as u64, Ordering::Relaxed);
    }
}

/// Cumulative `(rx_bytes, tx_bytes)` attributed to this server process.
#[inline]
pub fn traffic_totals() -> (u64, u64) {
    (
        TRAFFIC_RX.load(Ordering::Relaxed),
        TRAFFIC_TX.load(Ordering::Relaxed),
    )
}

#[inline]
fn traffic() -> (u64, u64) {
    traffic_totals()
}

#[cfg(target_os = "linux")]
type NetKey = String;
#[cfg(not(target_os = "linux"))]
type NetKey = u32;

#[derive(Clone)]
struct ProcSample {
    pid: u32,
    name: String,
    cpu_secs: f64,
    mem_bytes: u64,
    disk_read: u64,
    disk_write: u64,
}

#[derive(Clone)]
struct Sample {
    at: Instant,
    cpu_total: u64,
    cpu_idle: u64,
    mem_total: u64,
    mem_used: u64,
    net: HashMap<NetKey, (u64, u64)>,
    /// True when interface octet counters are 32-bit (Windows MIB_IFROW).
    net32: bool,
    /// Key is `(pid, process creation/start token)` so PID reuse never mixes
    /// two different processes' counters.
    procs: HashMap<(u32, u64), ProcSample>,
    traffic_rx: u64,
    traffic_tx: u64,
}

fn round_to(value: f64, digits: i32) -> f64 {
    if !value.is_finite() {
        return 0.0;
    }
    let p = 10f64.powi(digits);
    (value * p).round() / p
}

fn clamp(value: f64, low: f64, high: f64) -> f64 {
    if !value.is_finite() || value < low {
        low
    } else if value > high {
        high
    } else {
        value
    }
}

fn cpu_count() -> usize {
    std::thread::available_parallelism()
        .map(|n| n.get())
        .unwrap_or(1)
        .max(1)
}

#[cfg(windows)]
fn os_name() -> &'static str {
    "windows"
}

#[cfg(target_os = "linux")]
fn os_name() -> &'static str {
    if std::env::var_os("ANDROID_ROOT").is_some()
        || std::env::var_os("ANDROID_DATA").is_some()
        || std::env::var_os("ANDROID_ARGUMENT").is_some()
        || (std::path::Path::new("/system/build.prop").exists()
            && !std::path::Path::new("/etc/os-release").exists())
    {
        "android"
    } else {
        "linux"
    }
}

#[cfg(not(any(windows, target_os = "linux")))]
fn os_name() -> &'static str {
    "linux"
}

fn hostname() -> String {
    static HOST: OnceLock<String> = OnceLock::new();
    HOST.get_or_init(|| {
        for key in ["COMPUTERNAME", "HOSTNAME"] {
            if let Ok(value) = std::env::var(key) {
                let value = value.trim().to_string();
                if !value.is_empty() {
                    return value;
                }
            }
        }
        for path in ["/proc/sys/kernel/hostname", "/etc/hostname"] {
            if let Ok(text) = std::fs::read_to_string(path) {
                let value = text.trim();
                if !value.is_empty() {
                    return value.to_string();
                }
            }
        }
        "unknown".to_string()
    })
    .clone()
}

/// Delta of a monotonic byte counter; handles 32-bit wrap (Windows) and
/// treats counter resets as zero instead of a huge spike.
fn counter_delta(cur: u64, prev: u64, wrap32: bool) -> u64 {
    if cur >= prev {
        return cur - prev;
    }
    if wrap32 && prev > 0xF000_0000 && cur < 0x1000_0000 {
        return (cur + (1u64 << 32)) - prev;
    }
    0
}

fn build_snapshot(prev: &Sample, cur: &Sample) -> Value {
    let mut dt = cur.at.saturating_duration_since(prev.at).as_secs_f64();
    if !(dt > 0.0) {
        dt = 1e-6;
    }
    let cpus = cpu_count().max(1);

    let total_d = cur.cpu_total.saturating_sub(prev.cpu_total);
    let idle_d = cur.cpu_idle.saturating_sub(prev.cpu_idle).min(total_d);
    let cpu_percent = if total_d > 0 {
        clamp(100.0 * (total_d - idle_d) as f64 / total_d as f64, 0.0, 100.0)
    } else {
        0.0
    };

    let mem_total = cur.mem_total;
    let mem_used = cur.mem_used.min(mem_total);
    let mem_percent = if mem_total > 0 {
        100.0 * mem_used as f64 / mem_total as f64
    } else {
        0.0
    };

    let mut net_rx_bytes: u64 = 0;
    let mut net_tx_bytes: u64 = 0;
    for (key, &(rx, tx)) in &cur.net {
        let Some(&(old_rx, old_tx)) = prev.net.get(key) else {
            continue;
        };
        net_rx_bytes = net_rx_bytes.saturating_add(counter_delta(rx, old_rx, cur.net32));
        net_tx_bytes = net_tx_bytes.saturating_add(counter_delta(tx, old_tx, cur.net32));
    }
    let net_rx_mbps = net_rx_bytes as f64 * 8.0 / dt / MB;
    let net_tx_mbps = net_tx_bytes as f64 * 8.0 / dt / MB;

    let own_pid = std::process::id();
    let own_rx_bytes = counter_delta(cur.traffic_rx, prev.traffic_rx, false);
    let own_tx_bytes = counter_delta(cur.traffic_tx, prev.traffic_tx, false);
    let own_rx_mbps = own_rx_bytes as f64 * 8.0 / dt / MB;
    let own_tx_mbps = own_tx_bytes as f64 * 8.0 / dt / MB;

    let mut disk_read_bytes: u64 = 0;
    let mut disk_write_bytes: u64 = 0;
    let mut entries: Vec<(f64, u64, u32, Value)> = Vec::with_capacity(cur.procs.len());
    for (key, rec) in &cur.procs {
        if rec.pid == 0 {
            continue;
        }
        let (cpu_d, read_d, write_d) = match prev.procs.get(key) {
            Some(old) => (
                (rec.cpu_secs - old.cpu_secs).max(0.0),
                rec.disk_read.saturating_sub(old.disk_read),
                rec.disk_write.saturating_sub(old.disk_write),
            ),
            None => (0.0, 0, 0),
        };
        disk_read_bytes = disk_read_bytes.saturating_add(read_d);
        disk_write_bytes = disk_write_bytes.saturating_add(write_d);
        let proc_cpu = clamp(100.0 * (cpu_d / dt) / cpus as f64, 0.0, 100.0);
        let proc_mem_percent = if mem_total > 0 {
            100.0 * rec.mem_bytes as f64 / mem_total as f64
        } else {
            0.0
        };
        let is_own = rec.pid == own_pid;
        let value = json!({
            "pid": rec.pid,
            "name": rec.name,
            "cpu_percent": round_to(proc_cpu, 2),
            "mem_bytes": rec.mem_bytes,
            "mem_percent": round_to(proc_mem_percent, 2),
            "disk_read_mbps": round_to(read_d as f64 / dt / MB, 3),
            "disk_write_mbps": round_to(write_d as f64 / dt / MB, 3),
            "net_rx_mbps": if is_own { json!(round_to(own_rx_mbps, 3)) } else { Value::Null },
            "net_tx_mbps": if is_own { json!(round_to(own_tx_mbps, 3)) } else { Value::Null },
        });
        entries.push((round_to(proc_cpu, 2), rec.mem_bytes, rec.pid, value));
    }
    entries.sort_by(|a, b| {
        b.0.partial_cmp(&a.0)
            .unwrap_or(std::cmp::Ordering::Equal)
            .then_with(|| b.1.cmp(&a.1))
            .then_with(|| a.2.cmp(&b.2))
    });
    let processes: Vec<Value> = entries.into_iter().map(|item| item.3).collect();

    json!({
        "ts": chrono::Utc::now().timestamp_millis(),
        "hostname": hostname(),
        "os": os_name(),
        "cpu_count": cpus,
        "cpu_percent": round_to(cpu_percent, 2),
        "mem_total": mem_total,
        "mem_used": mem_used,
        "mem_percent": round_to(mem_percent, 2),
        "disk_read_mbps": round_to(disk_read_bytes as f64 / dt / MB, 3),
        "disk_write_mbps": round_to(disk_write_bytes as f64 / dt / MB, 3),
        "net_rx_mbps": round_to(net_rx_mbps, 3),
        "net_tx_mbps": round_to(net_tx_mbps, 3),
        "processes": processes,
    })
}

// ---------------------------------------------------------------------------
// Windows implementation (raw Win32 FFI, no extra crates)
// ---------------------------------------------------------------------------
#[cfg(windows)]
mod platform {
    use super::{traffic, ProcSample, Sample};
    use std::collections::HashMap;
    use std::ffi::c_void;
    use std::time::Instant;

    type Handle = *mut c_void;

    #[repr(C)]
    #[derive(Clone, Copy)]
    struct FileTime {
        low: u32,
        high: u32,
    }

    impl FileTime {
        fn value(self) -> u64 {
            ((self.high as u64) << 32) | self.low as u64
        }
    }

    #[repr(C)]
    #[allow(dead_code)]
    struct MemoryStatusEx {
        dw_length: u32,
        dw_memory_load: u32,
        ull_total_phys: u64,
        ull_avail_phys: u64,
        ull_total_page_file: u64,
        ull_avail_page_file: u64,
        ull_total_virtual: u64,
        ull_avail_virtual: u64,
        ull_avail_extended_virtual: u64,
    }

    #[repr(C)]
    struct ProcessEntry32W {
        dw_size: u32,
        cnt_usage: u32,
        th32_process_id: u32,
        th32_default_heap_id: usize,
        th32_module_id: u32,
        cnt_threads: u32,
        th32_parent_process_id: u32,
        pc_pri_class_base: i32,
        dw_flags: u32,
        sz_exe_file: [u16; 260],
    }

    #[repr(C)]
    struct ProcessMemoryCounters {
        cb: u32,
        page_fault_count: u32,
        peak_working_set_size: usize,
        working_set_size: usize,
        quota_peak_paged_pool_usage: usize,
        quota_paged_pool_usage: usize,
        quota_peak_non_paged_pool_usage: usize,
        quota_non_paged_pool_usage: usize,
        pagefile_usage: usize,
        peak_pagefile_usage: usize,
    }

    #[repr(C)]
    #[derive(Default, Clone, Copy)]
    struct IoCounters {
        read_operation_count: u64,
        write_operation_count: u64,
        other_operation_count: u64,
        read_transfer_count: u64,
        write_transfer_count: u64,
        other_transfer_count: u64,
    }

    #[repr(C)]
    #[derive(Clone, Copy)]
    #[allow(dead_code)]
    struct MibIfRow {
        wsz_name: [u16; 256],
        dw_index: u32,
        dw_type: u32,
        dw_mtu: u32,
        dw_speed: u32,
        dw_phys_addr_len: u32,
        b_phys_addr: [u8; 8],
        dw_admin_status: u32,
        dw_oper_status: u32,
        dw_last_change: u32,
        dw_in_octets: u32,
        dw_in_ucast_pkts: u32,
        dw_in_nucast_pkts: u32,
        dw_in_discards: u32,
        dw_in_errors: u32,
        dw_in_unknown_protos: u32,
        dw_out_octets: u32,
        dw_out_ucast_pkts: u32,
        dw_out_nucast_pkts: u32,
        dw_out_discards: u32,
        dw_out_errors: u32,
        dw_out_qlen: u32,
        dw_descr_len: u32,
        b_descr: [u8; 256],
    }

    // Layout must match the Win32 MIB_IFROW ABI exactly.
    const _: () = assert!(std::mem::size_of::<MibIfRow>() == 860);

    const TH32CS_SNAPPROCESS: u32 = 0x0000_0002;
    const PROC_ACCESS: u32 = 0x1000 | 0x0400 | 0x0010; // LIMITED | QUERY_INFORMATION | VM_READ
    const PROC_LIMITED: u32 = 0x1000; // PROCESS_QUERY_LIMITED_INFORMATION
    const IF_TYPE_SOFTWARE_LOOPBACK: u32 = 24;
    const ERROR_INSUFFICIENT_BUFFER: u32 = 122;

    #[link(name = "kernel32")]
    unsafe extern "system" {
        fn GetSystemTimes(idle: *mut FileTime, kernel: *mut FileTime, user: *mut FileTime) -> i32;
        fn GlobalMemoryStatusEx(buf: *mut MemoryStatusEx) -> i32;
        fn CreateToolhelp32Snapshot(flags: u32, pid: u32) -> Handle;
        fn Process32FirstW(snap: Handle, entry: *mut ProcessEntry32W) -> i32;
        fn Process32NextW(snap: Handle, entry: *mut ProcessEntry32W) -> i32;
        fn OpenProcess(access: u32, inherit: i32, pid: u32) -> Handle;
        fn GetProcessTimes(
            handle: Handle,
            creation: *mut FileTime,
            exit: *mut FileTime,
            kernel: *mut FileTime,
            user: *mut FileTime,
        ) -> i32;
        fn GetProcessIoCounters(handle: Handle, io: *mut IoCounters) -> i32;
        fn CloseHandle(handle: Handle) -> i32;
        #[link_name = "K32GetProcessMemoryInfo"]
        fn get_process_memory_info(
            handle: Handle,
            counters: *mut ProcessMemoryCounters,
            cb: u32,
        ) -> i32;
    }

    #[link(name = "iphlpapi")]
    unsafe extern "system" {
        fn GetIfTable(table: *mut c_void, size: *mut u32, order: i32) -> u32;
    }

    fn utf16_to_string(buf: &[u16]) -> String {
        let len = buf.iter().position(|&c| c == 0).unwrap_or(buf.len());
        String::from_utf16_lossy(&buf[..len])
    }

    fn query_process(pid: u32, name: String) -> Option<((u32, u64), ProcSample)> {
        unsafe {
            let mut handle = OpenProcess(PROC_ACCESS, 0, pid);
            if handle.is_null() {
                handle = OpenProcess(PROC_LIMITED, 0, pid);
            }
            if handle.is_null() {
                return None;
            }
            let mut creation = FileTime { low: 0, high: 0 };
            let mut exit_time = FileTime { low: 0, high: 0 };
            let mut kernel = FileTime { low: 0, high: 0 };
            let mut user = FileTime { low: 0, high: 0 };
            if GetProcessTimes(handle, &mut creation, &mut exit_time, &mut kernel, &mut user) == 0 {
                CloseHandle(handle);
                return None;
            }
            let start = creation.value();
            let cpu_secs = (kernel.value() + user.value()) as f64 * 1e-7;

            let mut pmc = ProcessMemoryCounters {
                cb: std::mem::size_of::<ProcessMemoryCounters>() as u32,
                page_fault_count: 0,
                peak_working_set_size: 0,
                working_set_size: 0,
                quota_peak_paged_pool_usage: 0,
                quota_paged_pool_usage: 0,
                quota_peak_non_paged_pool_usage: 0,
                quota_non_paged_pool_usage: 0,
                pagefile_usage: 0,
                peak_pagefile_usage: 0,
            };
            let mut mem_bytes = 0u64;
            if get_process_memory_info(handle, &mut pmc, pmc.cb) != 0 {
                mem_bytes = pmc.working_set_size as u64;
            }

            let mut io = IoCounters::default();
            let mut disk_read = 0u64;
            let mut disk_write = 0u64;
            if GetProcessIoCounters(handle, &mut io) != 0 {
                disk_read = io.read_transfer_count;
                disk_write = io.write_transfer_count;
            }
            CloseHandle(handle);

            Some((
                (pid, start),
                ProcSample {
                    pid,
                    name: if name.is_empty() { format!("pid-{pid}") } else { name },
                    cpu_secs,
                    mem_bytes,
                    disk_read,
                    disk_write,
                },
            ))
        }
    }

    fn collect_processes() -> HashMap<(u32, u64), ProcSample> {
        let mut out = HashMap::new();
        unsafe {
            let snap = CreateToolhelp32Snapshot(TH32CS_SNAPPROCESS, 0);
            if snap.is_null() || snap == (-1isize as Handle) {
                return out;
            }
            let mut entry: ProcessEntry32W = std::mem::zeroed();
            entry.dw_size = std::mem::size_of::<ProcessEntry32W>() as u32;
            let mut ok = Process32FirstW(snap, &mut entry) != 0;
            while ok {
                let pid = entry.th32_process_id;
                if pid > 0 {
                    let name = utf16_to_string(&entry.sz_exe_file);
                    if let Some((key, proc_sample)) = query_process(pid, name) {
                        out.insert(key, proc_sample);
                    }
                }
                ok = Process32NextW(snap, &mut entry) != 0;
            }
            CloseHandle(snap);
        }
        out
    }

    fn collect_net() -> HashMap<u32, (u64, u64)> {
        let mut out = HashMap::new();
        let row_size = std::mem::size_of::<MibIfRow>();
        let mut needed: u32 = 0;
        unsafe {
            GetIfTable(std::ptr::null_mut(), &mut needed, 0);
        }
        let mut cap = (needed as usize).max(16 * row_size + 4);
        for _ in 0..6 {
            let words = (cap + 3) / 4;
            let mut buf: Vec<u32> = vec![0; words];
            let mut size = (words * 4) as u32;
            let rc = unsafe { GetIfTable(buf.as_mut_ptr() as *mut c_void, &mut size, 0) };
            if rc == 0 {
                // GetIfTable fills MIB_IFTABLE: DWORD dwNumEntries followed by
                // dwNumEntries MIB_IFROW rows (row size 860 on Windows).
                let raw = unsafe {
                    std::slice::from_raw_parts(buf.as_ptr() as *const u8, words * 4)
                };
                let count = u32::from_le_bytes([raw[0], raw[1], raw[2], raw[3]]) as usize;
                if count > (raw.len() - 4) / row_size {
                    cap = 4 + count * row_size;
                    continue;
                }
                for i in 0..count {
                    let row = unsafe {
                        std::ptr::read_unaligned(
                            raw.as_ptr().add(4 + i * row_size) as *const MibIfRow
                        )
                    };
                    if row.dw_type == IF_TYPE_SOFTWARE_LOOPBACK {
                        continue;
                    }
                    let descr_len = (row.dw_descr_len as usize).min(row.b_descr.len());
                    let descr_bytes = &row.b_descr[..descr_len];
                    let end = descr_bytes
                        .iter()
                        .position(|&b| b == 0)
                        .unwrap_or(descr_bytes.len());
                    let descr =
                        String::from_utf8_lossy(&descr_bytes[..end]).trim().to_ascii_lowercase();
                    if descr.contains("loopback") {
                        continue;
                    }
                    // NDIS filter miniports duplicate their parent adapter's
                    // octet counters and carry a "-0000" instance suffix.
                    if descr.ends_with("-0000") {
                        continue;
                    }
                    let name = utf16_to_string(&row.wsz_name).to_ascii_lowercase();
                    if name.contains("loopback") {
                        continue;
                    }
                    out.insert(
                        row.dw_index,
                        (row.dw_in_octets as u64, row.dw_out_octets as u64),
                    );
                }
                break;
            }
            if rc == ERROR_INSUFFICIENT_BUFFER {
                if (size as usize) > cap {
                    cap = size as usize;
                } else {
                    cap = cap.saturating_mul(2);
                }
                continue;
            }
            break;
        }
        out
    }

    pub(super) fn sample() -> Sample {
        let at = Instant::now();
        let mut cpu_total = 0u64;
        let mut cpu_idle = 0u64;
        let mut mem_total = 0u64;
        let mut mem_used = 0u64;
        unsafe {
            let mut idle = FileTime { low: 0, high: 0 };
            let mut kernel = FileTime { low: 0, high: 0 };
            let mut user = FileTime { low: 0, high: 0 };
            if GetSystemTimes(&mut idle, &mut kernel, &mut user) != 0 {
                // GetSystemTimes: kernel time includes idle time.
                cpu_total = kernel.value().wrapping_add(user.value());
                cpu_idle = idle.value();
            }
            let mut status = MemoryStatusEx {
                dw_length: std::mem::size_of::<MemoryStatusEx>() as u32,
                dw_memory_load: 0,
                ull_total_phys: 0,
                ull_avail_phys: 0,
                ull_total_page_file: 0,
                ull_avail_page_file: 0,
                ull_total_virtual: 0,
                ull_avail_virtual: 0,
                ull_avail_extended_virtual: 0,
            };
            if GlobalMemoryStatusEx(&mut status) != 0 {
                mem_total = status.ull_total_phys;
                mem_used = status.ull_total_phys.saturating_sub(status.ull_avail_phys);
            }
        }
        let (traffic_rx, traffic_tx) = traffic();
        let procs = collect_processes();
        let net = collect_net();
        Sample {
            at,
            cpu_total,
            cpu_idle,
            mem_total,
            mem_used,
            net,
            net32: true,
            procs,
            traffic_rx,
            traffic_tx,
        }
    }
}

// ---------------------------------------------------------------------------
// Linux / Android implementation (/proc)
// ---------------------------------------------------------------------------
#[cfg(target_os = "linux")]
mod platform {
    use super::{traffic, ProcSample, Sample};
    use std::collections::HashMap;
    use std::io::Read;
    use std::sync::OnceLock;
    use std::time::Instant;

    const USER_HZ_FALLBACK: f64 = 100.0; // /proc/<pid>/stat reports USER_HZ ticks
    const PAGE_SIZE_FALLBACK: u64 = 4096;

    unsafe extern "C" {
        fn sysconf(name: i32) -> i64;
    }

    fn hz() -> f64 {
        static HZ: OnceLock<f64> = OnceLock::new();
        *HZ.get_or_init(|| {
            let value = unsafe { sysconf(2) }; // _SC_CLK_TCK
            if value > 0 {
                value as f64
            } else {
                USER_HZ_FALLBACK
            }
        })
    }

    fn page_size() -> u64 {
        static PAGE: OnceLock<u64> = OnceLock::new();
        *PAGE.get_or_init(|| {
            let value = unsafe { sysconf(30) }; // _SC_PAGESIZE
            if value > 0 {
                value as u64
            } else {
                PAGE_SIZE_FALLBACK
            }
        })
    }

    fn read_file(path: &str, limit: usize) -> Option<Vec<u8>> {
        let file = std::fs::File::open(path).ok()?;
        let mut buf = Vec::new();
        let _ = file.take(limit as u64).read_to_end(&mut buf);
        if buf.is_empty() {
            None
        } else {
            Some(buf)
        }
    }

    fn parse_cpu_stat(text: &str) -> (u64, u64) {
        for line in text.lines() {
            if !line.starts_with("cpu ") {
                continue;
            }
            let vals: Vec<u64> = line
                .split_whitespace()
                .skip(1)
                .filter_map(|s| s.parse().ok())
                .collect();
            if vals.len() < 4 {
                return (0, 0);
            }
            // user nice system idle iowait irq softirq steal [guest guest_nice]
            // guest/guest_nice are already accounted in user/nice.
            let n = vals.len().min(8);
            let total: u64 = vals[..n].iter().sum();
            let idle = vals[3] + vals.get(4).copied().unwrap_or(0);
            return (total, idle);
        }
        (0, 0)
    }

    fn parse_meminfo(text: &str) -> (u64, u64) {
        let mut total_kb = 0u64;
        let mut avail_kb: Option<u64> = None;
        let mut free_kb = 0u64;
        let mut buffers_kb = 0u64;
        let mut cached_kb = 0u64;
        for line in text.lines() {
            let Some((key, rest)) = line.split_once(':') else {
                continue;
            };
            let Some(first) = rest.split_whitespace().next() else {
                continue;
            };
            let Ok(value) = first.parse::<u64>() else {
                continue;
            };
            match key.trim() {
                "MemTotal" => total_kb = value,
                "MemAvailable" => avail_kb = Some(value),
                "MemFree" => free_kb = value,
                "Buffers" => buffers_kb = value,
                "Cached" => cached_kb = value,
                _ => {}
            }
        }
        let total = total_kb.saturating_mul(1024);
        let avail_kb =
            avail_kb.unwrap_or_else(|| free_kb.saturating_add(buffers_kb).saturating_add(cached_kb));
        let avail = avail_kb.saturating_mul(1024).min(total);
        (total, total.saturating_sub(avail))
    }

    fn parse_netdev(text: &str) -> HashMap<String, (u64, u64)> {
        let mut out = HashMap::new();
        for line in text.lines().skip(2) {
            let Some((name, rest)) = line.split_once(':') else {
                continue;
            };
            let name = name.trim();
            if name.is_empty() || name == "lo" {
                continue;
            }
            let cols: Vec<&str> = rest.split_whitespace().collect();
            if cols.len() < 9 {
                continue;
            }
            let (Ok(rx), Ok(tx)) = (cols[0].parse::<u64>(), cols[8].parse::<u64>()) else {
                continue;
            };
            out.insert(name.to_string(), (rx, tx));
        }
        out
    }

    struct RawProc {
        comm: String,
        utime: u64,
        stime: u64,
        starttime: u64,
        rss_pages: u64,
    }

    fn parse_stat(text: &str) -> Option<RawProc> {
        let left = text.find('(')?;
        let right = text.rfind(')')?;
        if right <= left {
            return None;
        }
        let comm = text[left + 1..right].to_string();
        let rest: Vec<&str> = text[right + 1..].split_whitespace().collect();
        // rest[0] is field 3 (state): field N maps to rest[N - 3].
        // utime=14 -> 11, stime=15 -> 12, starttime=22 -> 19, rss=24 -> 21
        if rest.len() < 22 {
            return None;
        }
        Some(RawProc {
            comm,
            utime: rest[11].parse().ok()?,
            stime: rest[12].parse().ok()?,
            starttime: rest[19].parse().ok()?,
            rss_pages: rest[21].parse().ok()?,
        })
    }

    fn proc_rss(pid: &str, fallback_pages: u64) -> u64 {
        if let Some(bytes) = read_file(&format!("/proc/{pid}/status"), 65536) {
            let text = String::from_utf8_lossy(&bytes);
            for line in text.lines() {
                if let Some(rest) = line.strip_prefix("VmRSS:") {
                    if let Some(kb) = rest.split_whitespace().next().and_then(|s| s.parse::<u64>().ok()) {
                        return kb.saturating_mul(1024);
                    }
                }
            }
        }
        if let Some(bytes) = read_file(&format!("/proc/{pid}/statm"), 256) {
            let text = String::from_utf8_lossy(&bytes);
            let mut parts = text.split_whitespace();
            let _size = parts.next();
            if let Some(resident) = parts.next().and_then(|s| s.parse::<u64>().ok()) {
                return resident.saturating_mul(page_size());
            }
        }
        fallback_pages.saturating_mul(page_size())
    }

    fn proc_io(pid: &str) -> (u64, u64) {
        let mut read_bytes = 0u64;
        let mut write_bytes = 0u64;
        if let Some(bytes) = read_file(&format!("/proc/{pid}/io"), 4096) {
            let text = String::from_utf8_lossy(&bytes);
            for line in text.lines() {
                if let Some((key, rest)) = line.split_once(':') {
                    match key.trim() {
                        "read_bytes" => {
                            if let Ok(v) = rest.trim().parse() {
                                read_bytes = v;
                            }
                        }
                        "write_bytes" => {
                            if let Ok(v) = rest.trim().parse() {
                                write_bytes = v;
                            }
                        }
                        _ => {}
                    }
                }
            }
        }
        (read_bytes, write_bytes)
    }

    fn collect_processes() -> HashMap<(u32, u64), ProcSample> {
        let mut out = HashMap::new();
        let Ok(entries) = std::fs::read_dir("/proc") else {
            return out;
        };
        for entry in entries.flatten() {
            let fname = entry.file_name();
            let Some(name) = fname.to_str() else {
                continue;
            };
            if !name.bytes().all(|b| b.is_ascii_digit()) {
                continue;
            }
            let Ok(pid) = name.parse::<u32>() else {
                continue;
            };
            if pid == 0 {
                continue;
            }
            let Some(stat) = read_file(&format!("/proc/{name}/stat"), 8192) else {
                continue;
            };
            let stat_text = String::from_utf8_lossy(&stat);
            let Some(raw) = parse_stat(&stat_text) else {
                continue;
            };
            let mem_bytes = proc_rss(name, raw.rss_pages);
            let (disk_read, disk_write) = proc_io(name);
            let cpu_secs = (raw.utime.saturating_add(raw.stime)) as f64 / hz();
            out.insert(
                (pid, raw.starttime),
                ProcSample {
                    pid,
                    name: if raw.comm.is_empty() { format!("pid-{pid}") } else { raw.comm },
                    cpu_secs,
                    mem_bytes,
                    disk_read,
                    disk_write,
                },
            );
        }
        out
    }

    pub(super) fn sample() -> Sample {
        let at = Instant::now();
        let (cpu_total, cpu_idle) = read_file("/proc/stat", 65536)
            .map(|bytes| parse_cpu_stat(&String::from_utf8_lossy(&bytes)))
            .unwrap_or((0, 0));
        let (mem_total, mem_used) = read_file("/proc/meminfo", 65536)
            .map(|bytes| parse_meminfo(&String::from_utf8_lossy(&bytes)))
            .unwrap_or((0, 0));
        let net = read_file("/proc/net/dev", 262144)
            .map(|bytes| parse_netdev(&String::from_utf8_lossy(&bytes)))
            .unwrap_or_default();
        let (traffic_rx, traffic_tx) = traffic();
        let procs = collect_processes();
        Sample {
            at,
            cpu_total,
            cpu_idle,
            mem_total,
            mem_used,
            net,
            net32: false,
            procs,
            traffic_rx,
            traffic_tx,
        }
    }
}

// ---------------------------------------------------------------------------
// Fallback for other platforms (keeps the crate building)
// ---------------------------------------------------------------------------
#[cfg(not(any(windows, target_os = "linux")))]
mod platform {
    use super::{traffic, Sample};
    use std::collections::HashMap;
    use std::time::Instant;

    pub(super) fn sample() -> Sample {
        let (traffic_rx, traffic_tx) = traffic();
        Sample {
            at: Instant::now(),
            cpu_total: 0,
            cpu_idle: 0,
            mem_total: 0,
            mem_used: 0,
            net: HashMap::new(),
            net32: false,
            procs: HashMap::new(),
            traffic_rx,
            traffic_tx,
        }
    }
}

fn sample_host() -> Sample {
    platform::sample()
}

static MONITOR: OnceLock<Mutex<Option<Sample>>> = OnceLock::new();

/// Return host + per-process metrics (delta since the previous call).
///
/// The first call takes a baseline, sleeps ~200 ms and computes from there.
/// Subsequent calls compute over the time since the previous call and update
/// the baseline.  Serialized with a process-wide mutex; call from a blocking
/// thread (e.g. `tokio::task::spawn_blocking`), never directly on a runtime
/// worker.
pub fn snapshot() -> Value {
    let mutex = MONITOR.get_or_init(|| Mutex::new(None));
    let mut guard = match mutex.lock() {
        Ok(guard) => guard,
        Err(poisoned) => poisoned.into_inner(),
    };
    let first = guard.is_none();
    let prev = match guard.take() {
        Some(sample) => sample,
        None => sample_host(),
    };
    if first {
        std::thread::sleep(WARMUP);
    }
    let cur = sample_host();
    let out = build_snapshot(&prev, &cur);
    *guard = Some(cur);
    out
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn snapshot_shape_own_pid_and_counters() {
        let before = traffic_totals();
        add_rx(1500);
        add_tx(2500);
        let after = traffic_totals();
        assert_eq!(after.0, before.0 + 1500);
        assert_eq!(after.1, before.1 + 2500);

        let snap = snapshot();
        assert!(snap["ts"].as_i64().unwrap_or(0) > 0);
        assert!(snap["hostname"].as_str().map(|s| !s.is_empty()).unwrap_or(false));
        assert!(matches!(snap["os"].as_str(), Some("windows" | "linux" | "android")));
        assert!(snap["cpu_count"].as_u64().unwrap_or(0) >= 1);
        let host_cpu = snap["cpu_percent"].as_f64().expect("cpu_percent");
        assert!((0.0..=100.0).contains(&host_cpu));
        let mem_total = snap["mem_total"].as_u64().expect("mem_total");
        let mem_used = snap["mem_used"].as_u64().expect("mem_used");
        assert!(mem_total > 0, "mem_total must be positive");
        assert!(mem_used <= mem_total);
        let mem_pct = snap["mem_percent"].as_f64().expect("mem_percent");
        assert!((0.0..=100.0).contains(&mem_pct));
        for key in ["net_rx_mbps", "net_tx_mbps", "disk_read_mbps", "disk_write_mbps"] {
            let v = snap[key].as_f64().unwrap_or_else(|| panic!("{key} must be a number"));
            assert!(v >= 0.0 && v.is_finite(), "{key} must be finite and >= 0");
        }

        let procs = snap["processes"].as_array().expect("processes array");
        assert!(!procs.is_empty(), "process list must not be empty");
        let own_pid = std::process::id() as u64;
        let mut saw_own = false;
        for proc in procs {
            let pid = proc["pid"].as_u64().expect("pid");
            assert!(pid > 0);
            assert!(proc["name"].as_str().is_some());
            let cpu = proc["cpu_percent"].as_f64().expect("cpu_percent");
            assert!((0.0..=100.0).contains(&cpu));
            let mem_bytes = proc["mem_bytes"].as_u64().expect("mem_bytes");
            let mem_pct = proc["mem_percent"].as_f64().expect("mem_percent");
            assert!((0.0..=100.0).contains(&mem_pct));
            assert!(proc["disk_read_mbps"].as_f64().unwrap_or(-1.0) >= 0.0);
            assert!(proc["disk_write_mbps"].as_f64().unwrap_or(-1.0) >= 0.0);
            if pid == own_pid {
                saw_own = true;
                assert!(mem_bytes > 0, "own process RSS should be positive");
                assert!(proc["net_rx_mbps"].is_number(), "own net_rx_mbps must be numeric");
                assert!(proc["net_tx_mbps"].is_number(), "own net_tx_mbps must be numeric");
            } else {
                assert!(proc["net_rx_mbps"].is_null(), "other net_rx_mbps must be null");
                assert!(proc["net_tx_mbps"].is_null(), "other net_tx_mbps must be null");
            }
        }
        assert!(saw_own, "own pid must be present in processes");

        // Second snapshot is a cheap delta from the first one.
        add_tx(4000);
        let snap2 = snapshot();
        assert!(snap2["ts"].as_i64().unwrap_or(0) >= snap["ts"].as_i64().unwrap_or(0));
        let procs2 = snap2["processes"].as_array().expect("processes array");
        assert!(procs2.iter().any(|p| p["pid"].as_u64() == Some(own_pid)));
    }
}
