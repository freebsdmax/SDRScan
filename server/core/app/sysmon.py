# SPDX-License-Identifier: GPL-3.0-or-later
"""Host and process resource monitor (Windows / Linux / Android, stdlib only).

The monitor is a process-wide singleton: snapshots are serialized with a lock
and CPU / disk / network rates are derived from deltas between two consecutive
samples.  The first call records a baseline, waits ~0.2 s and then computes, so
even the first response carries meaningful non-zero rates.

Windows uses Win32 APIs through ctypes (Toolhelp32, GetProcessTimes,
K32GetProcessMemoryInfo, GetProcessIoCounters, GetSystemTimes,
GlobalMemoryStatusEx, GetIfTable).  Linux and Android parse /proc and fall back
gracefully whenever a file or permission is unavailable.

The server's own network traffic is counted at the ASGI layer (HTTP bodies and
WebSocket frames) through the thread-safe ``add_rx`` / ``add_tx`` counters and
reported for the current process pid only; other processes report ``null``
because per-process network byte counters are not available portably.
"""
from __future__ import annotations

import os
import socket
import sys
import threading
import time
from typing import Any

_MB = 1_000_000.0  # 10^6 bytes, matching the API contract for disk MB/s

# ---------------------------------------------------------------------------
# Traffic counters (fed by the ASGI middleware; thread-safe)
# ---------------------------------------------------------------------------
_traffic_lock = threading.Lock()
_rx_bytes = 0
_tx_bytes = 0


def add_rx(num_bytes: int) -> None:
    """Count bytes received from clients (request bodies / incoming WS frames)."""
    global _rx_bytes
    if num_bytes <= 0:
        return
    with _traffic_lock:
        _rx_bytes += int(num_bytes)


def add_tx(num_bytes: int) -> None:
    """Count bytes sent to clients (response bodies / outgoing WS frames)."""
    global _tx_bytes
    if num_bytes <= 0:
        return
    with _traffic_lock:
        _tx_bytes += int(num_bytes)


def traffic_totals() -> tuple[int, int]:
    """Return cumulative ``(rx_bytes, tx_bytes)`` for this server process."""
    with _traffic_lock:
        return _rx_bytes, _tx_bytes


# ---------------------------------------------------------------------------
# Environment detection
# ---------------------------------------------------------------------------
def _is_android() -> bool:
    if not sys.platform.startswith("linux"):
        return False
    if (
        os.environ.get("ANDROID_ROOT")
        or os.environ.get("ANDROID_DATA")
        or "ANDROID_ARGUMENT" in os.environ
        or hasattr(sys, "getandroidapilevel")
    ):
        return True
    try:
        if os.path.exists("/system/build.prop") and not os.path.exists("/etc/os-release"):
            return True
    except OSError:
        pass
    return False


if sys.platform.startswith("win"):
    _OS_NAME = "windows"
elif _is_android():
    _OS_NAME = "android"
else:
    _OS_NAME = "linux"

try:
    _HOSTNAME = socket.gethostname() or "unknown"
except OSError:
    _HOSTNAME = "unknown"

_CPU_COUNT = max(1, int(os.cpu_count() or 1))
_OWN_PID = os.getpid()


def _clamp(value: float, low: float, high: float) -> float:
    if value != value:  # NaN
        return low
    if value < low:
        return low
    if value > high:
        return high
    return value


def _round(value: float, digits: int = 2) -> float:
    if value != value or value in (float("inf"), float("-inf")):
        return 0.0
    return round(value, digits)


# ---------------------------------------------------------------------------
# Windows implementation (ctypes / Win32)
# ---------------------------------------------------------------------------
if sys.platform == "win32":
    import ctypes
    from ctypes import wintypes

    _kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
    _psapi = None
    try:
        _get_process_memory_info = _kernel32.K32GetProcessMemoryInfo
    except AttributeError:  # very old Windows
        _psapi = ctypes.WinDLL("psapi", use_last_error=True)
        _get_process_memory_info = _psapi.GetProcessMemoryInfo
    _iphlpapi = ctypes.WinDLL("iphlpapi", use_last_error=True)

    class _FILETIME(ctypes.Structure):
        _fields_ = [
            ("dwLowDateTime", wintypes.DWORD),
            ("dwHighDateTime", wintypes.DWORD),
        ]

    class _MEMORYSTATUSEX(ctypes.Structure):
        _fields_ = [
            ("dwLength", wintypes.DWORD),
            ("dwMemoryLoad", wintypes.DWORD),
            ("ullTotalPhys", ctypes.c_ulonglong),
            ("ullAvailPhys", ctypes.c_ulonglong),
            ("ullTotalPageFile", ctypes.c_ulonglong),
            ("ullAvailPageFile", ctypes.c_ulonglong),
            ("ullTotalVirtual", ctypes.c_ulonglong),
            ("ullAvailVirtual", ctypes.c_ulonglong),
            ("ullAvailExtendedVirtual", ctypes.c_ulonglong),
        ]

    class _PROCESSENTRY32W(ctypes.Structure):
        _fields_ = [
            ("dwSize", wintypes.DWORD),
            ("cntUsage", wintypes.DWORD),
            ("th32ProcessID", wintypes.DWORD),
            ("th32DefaultHeapID", ctypes.c_size_t),
            ("th32ModuleID", wintypes.DWORD),
            ("cntThreads", wintypes.DWORD),
            ("th32ParentProcessID", wintypes.DWORD),
            ("pcPriClassBase", wintypes.LONG),
            ("dwFlags", wintypes.DWORD),
            ("szExeFile", wintypes.WCHAR * 260),
        ]

    class _PROCESS_MEMORY_COUNTERS(ctypes.Structure):
        _fields_ = [
            ("cb", wintypes.DWORD),
            ("PageFaultCount", wintypes.DWORD),
            ("PeakWorkingSetSize", ctypes.c_size_t),
            ("WorkingSetSize", ctypes.c_size_t),
            ("QuotaPeakPagedPoolUsage", ctypes.c_size_t),
            ("QuotaPagedPoolUsage", ctypes.c_size_t),
            ("QuotaPeakNonPagedPoolUsage", ctypes.c_size_t),
            ("QuotaNonPagedPoolUsage", ctypes.c_size_t),
            ("PagefileUsage", ctypes.c_size_t),
            ("PeakPagefileUsage", ctypes.c_size_t),
        ]

    class _IO_COUNTERS(ctypes.Structure):
        _fields_ = [
            ("ReadOperationCount", ctypes.c_ulonglong),
            ("WriteOperationCount", ctypes.c_ulonglong),
            ("OtherOperationCount", ctypes.c_ulonglong),
            ("ReadTransferCount", ctypes.c_ulonglong),
            ("WriteTransferCount", ctypes.c_ulonglong),
            ("OtherTransferCount", ctypes.c_ulonglong),
        ]

    class _MIB_IFROW(ctypes.Structure):
        _fields_ = [
            ("wszName", wintypes.WCHAR * 256),
            ("dwIndex", wintypes.DWORD),
            ("dwType", wintypes.DWORD),
            ("dwMtu", wintypes.DWORD),
            ("dwSpeed", wintypes.DWORD),
            ("dwPhysAddrLen", wintypes.DWORD),
            ("bPhysAddr", ctypes.c_ubyte * 8),
            ("dwAdminStatus", wintypes.DWORD),
            ("dwOperStatus", wintypes.DWORD),
            ("dwLastChange", wintypes.DWORD),
            ("dwInOctets", wintypes.DWORD),
            ("dwInUcastPkts", wintypes.DWORD),
            ("dwInNUcastPkts", wintypes.DWORD),
            ("dwInDiscards", wintypes.DWORD),
            ("dwInErrors", wintypes.DWORD),
            ("dwInUnknownProtos", wintypes.DWORD),
            ("dwOutOctets", wintypes.DWORD),
            ("dwOutUcastPkts", wintypes.DWORD),
            ("dwOutNUcastPkts", wintypes.DWORD),
            ("dwOutDiscards", wintypes.DWORD),
            ("dwOutErrors", wintypes.DWORD),
            ("dwOutQLen", wintypes.DWORD),
            ("dwDescrLen", wintypes.DWORD),
            ("bDescr", ctypes.c_ubyte * 256),
        ]

    _kernel32.GetSystemTimes.argtypes = [
        ctypes.POINTER(_FILETIME),
        ctypes.POINTER(_FILETIME),
        ctypes.POINTER(_FILETIME),
    ]
    _kernel32.GetSystemTimes.restype = wintypes.BOOL
    _kernel32.GlobalMemoryStatusEx.argtypes = [ctypes.POINTER(_MEMORYSTATUSEX)]
    _kernel32.GlobalMemoryStatusEx.restype = wintypes.BOOL
    _kernel32.CreateToolhelp32Snapshot.argtypes = [wintypes.DWORD, wintypes.DWORD]
    _kernel32.CreateToolhelp32Snapshot.restype = wintypes.HANDLE
    _kernel32.Process32FirstW.argtypes = [
        wintypes.HANDLE,
        ctypes.POINTER(_PROCESSENTRY32W),
    ]
    _kernel32.Process32FirstW.restype = wintypes.BOOL
    _kernel32.Process32NextW.argtypes = [
        wintypes.HANDLE,
        ctypes.POINTER(_PROCESSENTRY32W),
    ]
    _kernel32.Process32NextW.restype = wintypes.BOOL
    _kernel32.OpenProcess.argtypes = [wintypes.DWORD, wintypes.BOOL, wintypes.DWORD]
    _kernel32.OpenProcess.restype = wintypes.HANDLE
    _kernel32.GetProcessTimes.argtypes = [
        wintypes.HANDLE,
        ctypes.POINTER(_FILETIME),
        ctypes.POINTER(_FILETIME),
        ctypes.POINTER(_FILETIME),
        ctypes.POINTER(_FILETIME),
    ]
    _kernel32.GetProcessTimes.restype = wintypes.BOOL
    _kernel32.GetProcessIoCounters.argtypes = [
        wintypes.HANDLE,
        ctypes.POINTER(_IO_COUNTERS),
    ]
    _kernel32.GetProcessIoCounters.restype = wintypes.BOOL
    _kernel32.CloseHandle.argtypes = [wintypes.HANDLE]
    _kernel32.CloseHandle.restype = wintypes.BOOL
    _kernel32.GetCurrentProcessId.argtypes = []
    _kernel32.GetCurrentProcessId.restype = wintypes.DWORD
    _get_process_memory_info.argtypes = [
        wintypes.HANDLE,
        ctypes.POINTER(_PROCESS_MEMORY_COUNTERS),
        wintypes.DWORD,
    ]
    _get_process_memory_info.restype = wintypes.BOOL
    _iphlpapi.GetIfTable.argtypes = [
        ctypes.c_void_p,
        ctypes.POINTER(wintypes.ULONG),
        wintypes.BOOL,
    ]
    _iphlpapi.GetIfTable.restype = wintypes.DWORD

    _INVALID_HANDLE = ctypes.c_void_p(-1).value
    _PROC_ACCESS = 0x1000 | 0x0400 | 0x0010  # LIMITED | QUERY_INFORMATION | VM_READ
    _PROC_LIMITED = 0x1000  # PROCESS_QUERY_LIMITED_INFORMATION
    _IF_TYPE_SOFTWARE_LOOPBACK = 24
    _ERROR_INSUFFICIENT_BUFFER = 122
    _IFROW_SIZE = ctypes.sizeof(_MIB_IFROW)
    _PMC_SIZE = ctypes.sizeof(_PROCESS_MEMORY_COUNTERS)

    def _ft(ft: _FILETIME) -> int:
        return (int(ft.dwHighDateTime) << 32) | int(ft.dwLowDateTime)

    def _win_net() -> dict[int, tuple[int, int]]:
        out: dict[int, tuple[int, int]] = {}
        needed = wintypes.ULONG(0)
        try:
            _iphlpapi.GetIfTable(None, ctypes.byref(needed), False)
        except Exception:  # noqa: BLE001
            pass
        cap = max(int(needed.value), 16 * _IFROW_SIZE + 4)
        for _ in range(5):
            buf = ctypes.create_string_buffer(cap)
            size = wintypes.ULONG(cap)
            rc = _iphlpapi.GetIfTable(
                ctypes.cast(buf, ctypes.c_void_p), ctypes.byref(size), False
            )
            if rc == 0:
                # GetIfTable fills MIB_IFTABLE: DWORD dwNumEntries followed by
                # dwNumEntries MIB_IFROW rows (row size 860 on Windows).
                raw = buf.raw
                count = int.from_bytes(raw[:4], "little")
                if count > (len(raw) - 4) // _IFROW_SIZE:
                    cap = 4 + count * _IFROW_SIZE
                    continue
                for index in range(count):
                    row = _MIB_IFROW.from_buffer_copy(raw, 4 + index * _IFROW_SIZE)
                    if int(row.dwType) == _IF_TYPE_SOFTWARE_LOOPBACK:
                        continue
                    descr_len = min(int(row.dwDescrLen), 256)
                    descr = bytes(row.bDescr[:descr_len]).split(b"\0", 1)[0].decode(
                        "latin-1", "replace"
                    )
                    ldescr = descr.strip().lower()
                    if "loopback" in ldescr:
                        continue
                    # NDIS filter miniports duplicate their parent adapter's
                    # octet counters and carry a "-0000" instance suffix.
                    if ldescr.endswith("-0000"):
                        continue
                    name = str(row.wszName or "").lower()
                    if "loopback" in name:
                        continue
                    out[int(row.dwIndex)] = (
                        int(row.dwInOctets) & 0xFFFFFFFF,
                        int(row.dwOutOctets) & 0xFFFFFFFF,
                    )
                break
            if rc == _ERROR_INSUFFICIENT_BUFFER and int(size.value) > cap:
                cap = int(size.value)
                continue
            break
        return out

    def _win_proc(pid: int, name: str) -> tuple[tuple[int, int], tuple] | None:
        handle = _kernel32.OpenProcess(_PROC_ACCESS, False, pid)
        if not handle:
            handle = _kernel32.OpenProcess(_PROC_LIMITED, False, pid)
        if not handle:
            return None
        try:
            creation = _FILETIME()
            exit_time = _FILETIME()
            kernel = _FILETIME()
            user = _FILETIME()
            if not _kernel32.GetProcessTimes(
                handle,
                ctypes.byref(creation),
                ctypes.byref(exit_time),
                ctypes.byref(kernel),
                ctypes.byref(user),
            ):
                return None
            start = _ft(creation)
            cpu_secs = (_ft(kernel) + _ft(user)) * 1e-7
            mem_bytes = 0
            pmc = _PROCESS_MEMORY_COUNTERS()
            pmc.cb = _PMC_SIZE
            if _get_process_memory_info(handle, ctypes.byref(pmc), _PMC_SIZE):
                mem_bytes = int(pmc.WorkingSetSize)
            read_bytes = 0
            write_bytes = 0
            io = _IO_COUNTERS()
            if _kernel32.GetProcessIoCounters(handle, ctypes.byref(io)):
                read_bytes = int(io.ReadTransferCount)
                write_bytes = int(io.WriteTransferCount)
        finally:
            _kernel32.CloseHandle(handle)
        key = (pid, start)
        return key, (pid, name or f"pid-{pid}", cpu_secs, mem_bytes, read_bytes, write_bytes)

    def _win_procs() -> dict[tuple[int, int], tuple]:
        procs: dict[tuple[int, int], tuple] = {}
        snap = _kernel32.CreateToolhelp32Snapshot(0x00000002, 0)  # TH32CS_SNAPPROCESS
        if not snap or snap == _INVALID_HANDLE:
            return procs
        try:
            entry = _PROCESSENTRY32W()
            entry.dwSize = ctypes.sizeof(_PROCESSENTRY32W)
            ok = _kernel32.Process32FirstW(snap, ctypes.byref(entry))
            while ok:
                pid = int(entry.th32ProcessID)
                if pid > 0:
                    rec = _win_proc(pid, str(entry.szExeFile or ""))
                    if rec is not None:
                        procs[rec[0]] = rec[1]
                ok = _kernel32.Process32NextW(snap, ctypes.byref(entry))
        finally:
            _kernel32.CloseHandle(snap)
        return procs

    def _platform_sample() -> dict:
        cpu_total = 0
        cpu_idle = 0
        idle = _FILETIME()
        kernel = _FILETIME()
        user = _FILETIME()
        if _kernel32.GetSystemTimes(
            ctypes.byref(idle), ctypes.byref(kernel), ctypes.byref(user)
        ):
            # GetSystemTimes: kernel time includes idle time.
            cpu_total = _ft(kernel) + _ft(user)
            cpu_idle = _ft(idle)

        mem_total = 0
        mem_used = 0
        status = _MEMORYSTATUSEX()
        status.dwLength = ctypes.sizeof(_MEMORYSTATUSEX)
        if _kernel32.GlobalMemoryStatusEx(ctypes.byref(status)):
            mem_total = int(status.ullTotalPhys)
            mem_used = max(0, int(status.ullTotalPhys) - int(status.ullAvailPhys))

        return {
            "cpu_total": cpu_total,
            "cpu_idle": cpu_idle,
            "mem_total": mem_total,
            "mem_used": mem_used,
            "net": _win_net(),
            "net32": True,
            "procs": _win_procs(),
        }

# ---------------------------------------------------------------------------
# Linux / Android implementation (/proc)
# ---------------------------------------------------------------------------
else:
    _PROC = "/proc"

    def _sysconf(name: str, default: int) -> int:
        try:
            value = int(os.sysconf(name))
            return value if value > 0 else default
        except (AttributeError, OSError, ValueError):
            return default

    _CLK_TCK = float(_sysconf("SC_CLK_TCK", 100))
    _PAGE_SIZE = _sysconf("SC_PAGE_SIZE", 4096)

    def _read_bytes(path: str, limit: int = 1 << 20) -> bytes | None:
        try:
            with open(path, "rb") as fh:
                return fh.read(limit)
        except OSError:
            return None

    def _proc_stat() -> tuple[int, int]:
        raw = _read_bytes(f"{_PROC}/stat", 16384)
        if not raw:
            return 0, 0
        for line in raw.splitlines():
            if not line.startswith(b"cpu "):
                continue
            try:
                vals = [int(item) for item in line.split()[1:]]
            except ValueError:
                return 0, 0
            if len(vals) < 4:
                return 0, 0
            # user nice system idle iowait irq softirq steal guest guest_nice
            # guest/guest_nice are already accounted in user/nice.
            window = vals[: min(len(vals), 8)]
            total = sum(window)
            idle = vals[3] + (vals[4] if len(vals) > 4 else 0)
            return total, idle
        return 0, 0

    def _loadavg() -> float:
        """1-minute load average; /proc/loadavg is readable on some Androids
        where /proc/stat is blocked by SELinux."""
        raw = _read_bytes(f"{_PROC}/loadavg", 256)
        if raw:
            try:
                return max(0.0, float(raw.split()[0]))
            except (ValueError, IndexError):
                pass
        try:
            return max(0.0, float(os.getloadavg()[0]))
        except (AttributeError, OSError, ValueError):
            return 0.0

    def _proc_meminfo() -> tuple[int, int]:
        raw = _read_bytes(f"{_PROC}/meminfo", 65536)
        if not raw:
            return 0, 0
        info: dict[bytes, int] = {}
        for line in raw.splitlines():
            key, sep, rest = line.partition(b":")
            if not sep:
                continue
            parts = rest.split()
            if not parts:
                continue
            try:
                info[key.strip()] = int(parts[0])
            except ValueError:
                continue
        total = info.get(b"MemTotal", 0) * 1024
        if b"MemAvailable" in info:
            avail = info[b"MemAvailable"] * 1024
        else:
            avail = (
                info.get(b"MemFree", 0)
                + info.get(b"Buffers", 0)
                + info.get(b"Cached", 0)
            ) * 1024
        avail = max(0, min(avail, total))
        return total, max(0, total - avail)

    def _proc_netdev() -> dict[str, tuple[int, int]]:
        raw = _read_bytes(f"{_PROC}/net/dev", 262144)
        out: dict[str, tuple[int, int]] = {}
        if not raw:
            return out
        for line in raw.splitlines()[2:]:
            name, sep, rest = line.partition(b":")
            if not sep:
                continue
            name = name.strip()
            if not name or name == b"lo":
                continue
            cols = rest.split()
            if len(cols) < 9:
                continue
            try:
                out[name.decode("utf-8", "replace")] = (int(cols[0]), int(cols[8]))
            except ValueError:
                continue
        return out

    def _sysfs_netdev() -> dict[str, tuple[int, int]]:
        """Fallback for Android where /proc/net/dev may be SELinux-blocked."""
        out: dict[str, tuple[int, int]] = {}
        base = "/sys/class/net"
        try:
            names = os.listdir(base)
        except OSError:
            return out
        for name in names:
            if name == "lo":
                continue
            try:
                with open(f"{base}/{name}/statistics/rx_bytes", "rb") as fh:
                    rx = int(fh.read(64).strip())
                with open(f"{base}/{name}/statistics/tx_bytes", "rb") as fh:
                    tx = int(fh.read(64).strip())
            except (OSError, ValueError):
                continue
            out[name] = (rx, tx)
        return out

    def _sysfs_cpuidle() -> tuple[int, int]:
        """Idle-time fallback for Android where /proc/stat is blocked.

        Returns (sum of cpuidle state times in microseconds, number of CPUs).
        """
        base = "/sys/devices/system/cpu"
        try:
            names = [n for n in os.listdir(base) if n.startswith("cpu") and n[3:].isdigit()]
        except OSError:
            return 0, 0
        total = 0
        used = 0
        for name in names:
            idle_dir = f"{base}/{name}/cpuidle"
            try:
                states = [s for s in os.listdir(idle_dir) if s.startswith("state")]
            except OSError:
                continue
            cpu_total = 0
            cpu_ok = False
            for state in states:
                try:
                    with open(f"{idle_dir}/{state}/time", "rb") as fh:
                        cpu_total += int(fh.read(64).strip())
                    cpu_ok = True
                except (OSError, ValueError):
                    continue
            if cpu_ok:
                total += cpu_total
                used += 1
        return total, used

    def _android_traffic() -> dict[str, tuple[int, int]]:
        """Host-wide network octets via Android TrafficStats (the /proc/net/dev
        file is SELinux-blocked for apps on modern Android)."""
        if _OS_NAME != "android":
            return {}
        try:
            from android.net import TrafficStats  # type: ignore

            rx = int(TrafficStats.getTotalRxBytes())
            tx = int(TrafficStats.getTotalTxBytes())
        except Exception:  # noqa: BLE001
            return {}
        if rx < 0 or tx < 0:
            return {}
        return {"__android_total__": (rx, tx)}

    def _proc_rss(base: str, stat_rss_pages: str) -> int:
        raw = _read_bytes(f"{base}/status", 65536)
        if raw:
            for line in raw.splitlines():
                if line.startswith(b"VmRSS:"):
                    parts = line.split()
                    if len(parts) >= 2:
                        try:
                            return int(parts[1]) * 1024
                        except ValueError:
                            break
        raw = _read_bytes(f"{base}/statm", 256)
        if raw:
            parts = raw.split()
            if len(parts) >= 2:
                try:
                    return int(parts[1]) * _PAGE_SIZE
                except ValueError:
                    pass
        try:
            return max(0, int(stat_rss_pages)) * _PAGE_SIZE
        except ValueError:
            return 0

    def _proc_io(base: str) -> tuple[int, int]:
        raw = _read_bytes(f"{base}/io", 4096)
        if not raw:
            return 0, 0
        read_bytes = 0
        write_bytes = 0
        for line in raw.splitlines():
            key, sep, rest = line.partition(b":")
            if not sep:
                continue
            key = key.strip()
            try:
                if key == b"read_bytes":
                    read_bytes = int(rest.strip())
                elif key == b"write_bytes":
                    write_bytes = int(rest.strip())
            except ValueError:
                continue
        return read_bytes, write_bytes

    def _proc_procs() -> dict[tuple[int, int], tuple]:
        procs: dict[tuple[int, int], tuple] = {}
        try:
            entries = os.listdir(_PROC)
        except OSError:
            return procs
        for entry in entries:
            if not entry.isdigit():
                continue
            try:
                pid = int(entry)
            except ValueError:
                continue
            if pid <= 0:
                continue
            base = f"{_PROC}/{entry}"
            raw = _read_bytes(f"{base}/stat", 8192)
            if not raw:
                continue
            try:
                text = raw.decode("utf-8", "replace")
                left = text.find("(")
                right = text.rfind(")")
                if left < 0 or right <= left:
                    continue
                name = text[left + 1 : right]
                rest = text[right + 2 :].split()
                if len(rest) < 22:
                    continue
                utime = int(rest[11])
                stime = int(rest[12])
                starttime = int(rest[19])  # field 22: guards against PID reuse
                stat_rss = rest[21]  # field 24: rss in pages
            except (ValueError, IndexError):
                continue
            cpu_secs = (utime + stime) / _CLK_TCK
            mem_bytes = _proc_rss(base, stat_rss)
            read_bytes, write_bytes = _proc_io(base)
            procs[(pid, starttime)] = (
                pid,
                name or f"pid-{pid}",
                cpu_secs,
                mem_bytes,
                read_bytes,
                write_bytes,
            )
        return procs

    def _platform_sample() -> dict:
        cpu_total, cpu_idle = _proc_stat()
        idle_us, idle_cpus = _sysfs_cpuidle() if cpu_total == 0 else (0, 0)
        mem_total, mem_used = _proc_meminfo()
        net = _proc_netdev()
        if not net:
            net = _sysfs_netdev()
        if not net:
            net = _android_traffic()
        return {
            "cpu_total": cpu_total,
            "cpu_idle": cpu_idle,
            "load1": _loadavg(),
            "cpu_idle_us": idle_us,
            "cpu_idle_cpus": idle_cpus,
            "mem_total": mem_total,
            "mem_used": mem_used,
            "net": net,
            "net32": False,
            "procs": _proc_procs(),
        }


# ---------------------------------------------------------------------------
# Sampling and delta computation
# ---------------------------------------------------------------------------
def _sample() -> dict:
    mono = time.monotonic()
    wall = time.time()
    base: dict[str, Any] = {
        "mono": mono,
        "wall": wall,
        "cpu_total": 0,
        "cpu_idle": 0,
        "load1": 0.0,
        "cpu_idle_us": 0,
        "cpu_idle_cpus": 0,
        "mem_total": 0,
        "mem_used": 0,
        "net": {},
        "net32": False,
        "procs": {},
    }
    try:
        collected = _platform_sample()
    except Exception:  # noqa: BLE001 - never fail the endpoint
        collected = {}
    base.update(collected)
    base["traffic"] = traffic_totals()
    return base


def _counter_delta(cur: int, prev: int, wrap32: bool) -> int:
    delta = cur - prev
    if delta >= 0:
        return delta
    if wrap32 and prev > 0xF0000000 and cur < 0x10000000:
        # 32-bit MIB_IFROW octet counter wrapped between samples.
        return (cur + (1 << 32)) - prev
    return 0  # counter reset / interface re-created


def _compute(prev: dict, cur: dict) -> dict:
    dt = cur["mono"] - prev["mono"]
    if dt <= 0:
        dt = 1e-6
    cpu_count = _CPU_COUNT

    # Host CPU: total/IDLE counters (Windows kernel time includes idle).
    total_d = max(0, int(cur["cpu_total"]) - int(prev["cpu_total"]))
    idle_d = max(0, int(cur["cpu_idle"]) - int(prev["cpu_idle"]))
    if total_d > 0:
        busy_d = max(0, min(total_d, total_d - idle_d))
        cpu_percent = _clamp(100.0 * busy_d / total_d, 0.0, 100.0)
    else:
        # /proc/stat unavailable (restricted Android): use cpuidle state time
        # deltas when readable, otherwise fall back to the load average.
        idle_us_cur = int(cur.get("cpu_idle_us") or 0)
        idle_us_prev = int(prev.get("cpu_idle_us") or 0)
        idle_cpus = int(cur.get("cpu_idle_cpus") or 0)
        if idle_us_cur > 0 and idle_us_prev > 0 and idle_us_cur >= idle_us_prev and idle_cpus > 0:
            idle_frac = (idle_us_cur - idle_us_prev) / (dt * 1_000_000.0 * idle_cpus)
            cpu_percent = _clamp(100.0 * (1.0 - idle_frac), 0.0, 100.0)
        else:
            load1 = max(0.0, float(cur.get("load1") or 0.0))
            cpu_percent = _clamp(100.0 * load1 / cpu_count, 0.0, 100.0) if load1 > 0 else 0.0

    mem_total = max(0, int(cur["mem_total"]))
    mem_used = max(0, min(int(cur["mem_used"]), mem_total)) if mem_total else 0
    mem_percent = (100.0 * mem_used / mem_total) if mem_total > 0 else 0.0

    # Host network (all non-loopback interfaces, per-interface deltas).
    prev_net = prev.get("net") or {}
    net_rx_bytes = 0
    net_tx_bytes = 0
    wrap32 = bool(cur.get("net32"))
    for key, values in (cur.get("net") or {}).items():
        old = prev_net.get(key)
        if old is None:
            continue
        try:
            rx, tx = int(values[0]), int(values[1])
            old_rx, old_tx = int(old[0]), int(old[1])
        except (TypeError, ValueError, IndexError):
            continue
        net_rx_bytes += _counter_delta(rx, old_rx, wrap32)
        net_tx_bytes += _counter_delta(tx, old_tx, wrap32)
    net_rx_mbps = net_rx_bytes * 8.0 / dt / _MB
    net_tx_mbps = net_tx_bytes * 8.0 / dt / _MB

    # Own-process network traffic from the ASGI counters.
    cur_traffic = cur.get("traffic") or (0, 0)
    prev_traffic = prev.get("traffic") or (0, 0)
    own_rx_bytes = _counter_delta(int(cur_traffic[0]), int(prev_traffic[0]), False)
    own_tx_bytes = _counter_delta(int(cur_traffic[1]), int(prev_traffic[1]), False)
    own_rx_mbps = own_rx_bytes * 8.0 / dt / _MB
    own_tx_mbps = own_tx_bytes * 8.0 / dt / _MB

    prev_procs = prev.get("procs") or {}
    rows: list[dict[str, Any]] = []
    disk_read_bytes = 0
    disk_write_bytes = 0
    own_pid = _OWN_PID
    for key, rec in (cur.get("procs") or {}).items():
        try:
            pid, name, cpu_secs, mem_bytes, read_bytes, write_bytes = rec
            pid = int(pid)
            mem_bytes = max(0, int(mem_bytes))
        except (TypeError, ValueError):
            continue
        if pid <= 0:
            continue
        old = prev_procs.get(key)  # key = (pid, create/start time): no PID reuse mixups
        if old is not None:
            cpu_d = max(0.0, float(cpu_secs) - float(old[2]))
            read_d = max(0, int(read_bytes) - int(old[4]))
            write_d = max(0, int(write_bytes) - int(old[5]))
        else:
            cpu_d = 0.0
            read_d = 0
            write_d = 0
        disk_read_bytes += read_d
        disk_write_bytes += write_d
        proc_cpu = _clamp(100.0 * (cpu_d / dt) / cpu_count, 0.0, 100.0)
        is_own = pid == own_pid
        rows.append(
            {
                "pid": pid,
                "name": str(name),
                "cpu_percent": _round(proc_cpu, 2),
                "mem_bytes": mem_bytes,
                "mem_percent": _round(100.0 * mem_bytes / mem_total, 2)
                if mem_total > 0
                else 0.0,
                "disk_read_mbps": _round(read_d / dt / _MB, 3),
                "disk_write_mbps": _round(write_d / dt / _MB, 3),
                "net_rx_mbps": _round(own_rx_mbps, 3) if is_own else None,
                "net_tx_mbps": _round(own_tx_mbps, 3) if is_own else None,
            }
        )

    rows.sort(key=lambda item: (-item["cpu_percent"], -item["mem_bytes"], item["pid"]))
    return {
        "ts": int(cur["wall"] * 1000),
        "hostname": _HOSTNAME,
        "os": _OS_NAME,
        "cpu_count": cpu_count,
        "cpu_percent": _round(cpu_percent, 2),
        "mem_total": mem_total,
        "mem_used": mem_used,
        "mem_percent": _round(mem_percent, 2),
        "net_rx_mbps": _round(net_rx_mbps, 3),
        "net_tx_mbps": _round(net_tx_mbps, 3),
        "disk_read_mbps": _round(disk_read_bytes / dt / _MB, 3),
        "disk_write_mbps": _round(disk_write_bytes / dt / _MB, 3),
        "processes": rows,
    }


class _Monitor:
    """Serialized delta monitor; first snapshot warms up for ~0.2 s."""

    def __init__(self, warmup_s: float = 0.2) -> None:
        self._lock = threading.Lock()
        self._prev: dict | None = None
        self._warmup_s = warmup_s

    def snapshot(self) -> dict:
        with self._lock:
            if self._prev is None:
                prev = _sample()
                if self._warmup_s > 0:
                    time.sleep(self._warmup_s)
                cur = _sample()
                result = _compute(prev, cur)
                self._prev = cur
                return result
            prev = self._prev
            cur = _sample()
            result = _compute(prev, cur)
            self._prev = cur
            return result

    def reset(self) -> None:
        with self._lock:
            self._prev = None


_monitor = _Monitor()


def snapshot() -> dict:
    """Return host + per-process metrics (delta since the previous call)."""
    return _monitor.snapshot()


def reset() -> None:
    """Drop the previous sample; the next call takes a fresh warm-up baseline."""
    _monitor.reset()
