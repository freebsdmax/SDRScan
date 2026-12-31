# SPDX-License-Identifier: GPL-3.0-or-later
"""Automatic SDR discovery and rtl_tcp process management.

In ``auto`` (the default) the server finds every connected RTL-SDR dongle,
starts one local ``rtl_tcp`` per dongle on its own port, enumerates SDRplay
RSP receivers through the SDRplay API and combines all found receivers into a
single :class:`MultiDevice` panorama.  Explicit backends (``rtltcp``,
``sdrplay``, ``mock``) keep their single-receiver behaviour.
"""
from __future__ import annotations

import asyncio
import contextlib
import dataclasses
import logging
import os
import re
import shutil
import socket
import subprocess
import sys
import time
from pathlib import Path

from .. import config
from .base import SdrDevice
from .b200 import B200Device, list_b200_devices
from .fobos import FobosDevice, list_fobos_devices
from .hackrf import HackrfDevice, list_hackrf_devices
from .mock import MockDevice
from .multi import MultiDevice
from .rtlsdr import RtlSdrDevice, library_path, rtlsdr_direct_count
from .rtltcp import RtltcpDevice
from .sdrplay import SdrplayDevice, list_sdrplay_devices

log = logging.getLogger(__name__)

LOCAL_HOST = "127.0.0.1"
MAX_RTL_DEVICES = 8
_RTL_PIDS = {"2832", "2838", "2880"}
_HACKRF_PIDS = {"6089", "604b", "cc15"}
_B200_VIDS = {"2500"}


# ---------------------------------------------------------------------------
# rtl_tcp executable / device discovery
# ---------------------------------------------------------------------------
def find_rtl_tcp_exe() -> Path | None:
    """Locate rtl_tcp beside the server, in the vendor tree or on PATH."""
    names = ("rtl_tcp.exe", "rtl_tcp") if os.name == "nt" else ("rtl_tcp",)
    candidates: list[Path] = []
    raw = str(getattr(config, "RTL_TCP_EXE", "") or "").strip().strip('"')
    if raw:
        p = Path(raw).expanduser()
        if p.is_absolute():
            candidates.append(p)
        else:
            candidates.append(Path(shutil.which(raw) or raw))

    roots = [
        Path(sys.executable).resolve().parent,
        config.PROJECT_DIR,
        config.SERVER_DIR,
    ]
    if getattr(sys, "frozen", False):
        roots.insert(0, Path(sys.executable).resolve().parent)
    for root in roots:
        for sub in (
            Path("."),
            Path("vendor") / "windows-rtlsdr",
            Path("vendor") / "rtlsdr",
            Path("windows-rtlsdr"),
        ):
            for name in names:
                candidates.append(root / sub / name)
    for name in names:
        found = shutil.which(name)
        if found:
            candidates.append(Path(found))

    seen: set[str] = set()
    for candidate in candidates:
        try:
            key = str(candidate.resolve()).lower()
        except OSError:
            key = str(candidate).lower()
        if key in seen:
            continue
        seen.add(key)
        try:
            if candidate.is_file():
                return candidate
        except OSError:
            continue
    return None


def _enumerate_rtl_count() -> int | None:
    """Number of USB RTL-SDR dongles, or None when enumeration is unavailable."""
    if os.name == "nt":
        script = (
            "$ids = Get-PnpDevice -PresentOnly -ErrorAction SilentlyContinue | "
            "Where-Object { $_.InstanceId -match 'VID_0BDA&PID_(2832|2838|2880)' "
            "-and $_.InstanceId -notmatch '&MI_' } | "
            "ForEach-Object { $_.InstanceId }; "
            "if ($ids) { $ids | Sort-Object -Unique }"
        )
        try:
            kwargs: dict = {"capture_output": True, "text": True, "timeout": 6}
            if hasattr(subprocess, "CREATE_NO_WINDOW"):
                kwargs["creationflags"] = subprocess.CREATE_NO_WINDOW
            res = subprocess.run(
                ["powershell", "-NoProfile", "-NonInteractive", "-Command", script],
                **kwargs,
            )
            if res.returncode != 0:
                return None
            ids = {
                line.strip()
                for line in str(res.stdout or "").splitlines()
                if "VID_0BDA" in line.upper()
            }
            return len(ids)
        except Exception as exc:  # noqa: BLE001
            log.debug("RTL-SDR PnP enumeration failed: %s", exc)
            return None

    base = Path("/sys/bus/usb/devices")
    if base.exists():
        found: set[tuple[str, str, str]] = set()
        try:
            for entry in base.iterdir():
                try:
                    vid = (entry / "idVendor").read_text().strip().lower()
                    pid = (entry / "idProduct").read_text().strip().lower()
                except OSError:
                    continue
                if vid == "0bda" and pid in _RTL_PIDS:
                    # USB device directories (e.g. "1-2") are unique even when
                    # several dongles report an empty serial string.
                    found.add((vid, pid, entry.name))
            return len(found)
        except Exception as exc:  # noqa: BLE001
            log.debug("RTL-SDR sysfs enumeration failed: %s", exc)
            return None
    return None


def _enumerate_sdrplay_count() -> int:
    """Count SDRplay RSP USB devices (also when another process holds the API)."""
    if os.name == "nt":
        script = (
            "$ids = Get-PnpDevice -PresentOnly -ErrorAction SilentlyContinue | "
            "Where-Object { $_.InstanceId -match 'VID_1DF7' -and $_.InstanceId -notmatch '&MI_' } | "
            "ForEach-Object { $_.InstanceId }; "
            "if ($ids) { $ids | Sort-Object -Unique }"
        )
        try:
            kwargs: dict = {"capture_output": True, "text": True, "timeout": 6}
            if hasattr(subprocess, "CREATE_NO_WINDOW"):
                kwargs["creationflags"] = subprocess.CREATE_NO_WINDOW
            res = subprocess.run(
                ["powershell", "-NoProfile", "-NonInteractive", "-Command", script],
                **kwargs,
            )
            if res.returncode != 0:
                return 0
            return len({
                line.strip()
                for line in str(res.stdout or "").splitlines()
                if "VID_1DF7" in line.upper()
            })
        except Exception as exc:  # noqa: BLE001
            log.debug("SDRplay PnP enumeration failed: %s", exc)
            return 0
    base = Path("/sys/bus/usb/devices")
    if base.exists():
        count = 0
        try:
            for entry in base.iterdir():
                try:
                    vid = (entry / "idVendor").read_text().strip().lower()
                except OSError:
                    continue
                if vid == "1df7":
                    count += 1
        except Exception:  # noqa: BLE001
            return 0
        return count
    return 0


def _enumerate_fobos_count() -> int:
    """Count Fobos SDR USB devices even when libusb cannot open them yet."""
    if os.name == "nt":
        script = (
            "$ids = Get-PnpDevice -PresentOnly -ErrorAction SilentlyContinue | "
            "Where-Object { $_.InstanceId -match 'VID_16D0&PID_132E' } | "
            "ForEach-Object { $_.InstanceId }; "
            "if ($ids) { $ids | Sort-Object -Unique }"
        )
        try:
            kwargs: dict = {"capture_output": True, "text": True, "timeout": 6}
            if hasattr(subprocess, "CREATE_NO_WINDOW"):
                kwargs["creationflags"] = subprocess.CREATE_NO_WINDOW
            res = subprocess.run(
                ["powershell", "-NoProfile", "-NonInteractive", "-Command", script],
                **kwargs,
            )
            if res.returncode != 0:
                return 0
            return len({
                line.strip()
                for line in str(res.stdout or "").splitlines()
                if "VID_16D0" in line.upper() and "PID_132E" in line.upper()
            })
        except Exception as exc:  # noqa: BLE001
            log.debug("Fobos PnP enumeration failed: %s", exc)
            return 0
    base = Path("/sys/bus/usb/devices")
    if base.exists():
        count = 0
        try:
            for entry in base.iterdir():
                try:
                    vid = (entry / "idVendor").read_text().strip().lower()
                    pid = (entry / "idProduct").read_text().strip().lower()
                except OSError:
                    continue
                if vid == "16d0" and pid == "132e":
                    count += 1
        except Exception:  # noqa: BLE001
            return 0
        return count
    return 0


def _enumerate_hackrf_count() -> int:
    """Count HackRF USB devices even when libusb cannot open them yet."""
    if os.name == "nt":
        script = (
            "$ids = Get-PnpDevice -PresentOnly -ErrorAction SilentlyContinue | "
            "Where-Object { $_.InstanceId -match 'VID_1D50&PID_(6089|604B|CC15)' -and "
            "$_.InstanceId -notmatch '&MI_' } | "
            "ForEach-Object { $_.InstanceId }; "
            "if ($ids) { $ids | Sort-Object -Unique }"
        )
        try:
            kwargs: dict = {"capture_output": True, "text": True, "timeout": 6}
            if hasattr(subprocess, "CREATE_NO_WINDOW"):
                kwargs["creationflags"] = subprocess.CREATE_NO_WINDOW
            res = subprocess.run(
                ["powershell", "-NoProfile", "-NonInteractive", "-Command", script],
                **kwargs,
            )
            if res.returncode != 0:
                return 0
            return len({
                line.strip()
                for line in str(res.stdout or "").splitlines()
                if "VID_1D50" in line.upper()
            })
        except Exception as exc:  # noqa: BLE001
            log.debug("HackRF PnP enumeration failed: %s", exc)
            return 0
    base = Path("/sys/bus/usb/devices")
    if base.exists():
        count = 0
        try:
            for entry in base.iterdir():
                try:
                    vid = (entry / "idVendor").read_text().strip().lower()
                    pid = (entry / "idProduct").read_text().strip().lower()
                except OSError:
                    continue
                if vid == "1d50" and pid in _HACKRF_PIDS:
                    count += 1
        except Exception:  # noqa: BLE001
            return 0
        return count
    return 0


def _enumerate_b200_count() -> int:
    """Count Ettus/NI USRP B2xx USB devices even when UHD cannot open them."""
    if os.name == "nt":
        script = (
            "$ids = Get-PnpDevice -PresentOnly -ErrorAction SilentlyContinue | "
            "Where-Object { $_.InstanceId -match 'VID_2500' -and $_.InstanceId -notmatch '&MI_' } | "
            "ForEach-Object { $_.InstanceId }; "
            "if ($ids) { $ids | Sort-Object -Unique }"
        )
        try:
            kwargs: dict = {"capture_output": True, "text": True, "timeout": 6}
            if hasattr(subprocess, "CREATE_NO_WINDOW"):
                kwargs["creationflags"] = subprocess.CREATE_NO_WINDOW
            res = subprocess.run(
                ["powershell", "-NoProfile", "-NonInteractive", "-Command", script],
                **kwargs,
            )
            if res.returncode != 0:
                return 0
            return len({
                line.strip()
                for line in str(res.stdout or "").splitlines()
                if "VID_2500" in line.upper()
            })
        except Exception as exc:  # noqa: BLE001
            log.debug("B200 PnP enumeration failed: %s", exc)
            return 0
    base = Path("/sys/bus/usb/devices")
    if base.exists():
        count = 0
        try:
            for entry in base.iterdir():
                try:
                    vid = (entry / "idVendor").read_text().strip().lower()
                except OSError:
                    continue
                if vid in _B200_VIDS:
                    count += 1
        except Exception:  # noqa: BLE001
            return 0
        return count
    return 0


def _enumerate_usb_counts() -> tuple[int, int, int, int, int] | None:
    """Return (RTL-SDR, SDRplay RSP, Fobos SDR, HackRF, B200) USB counts in one pass.

    ``None`` means enumeration failed (PowerShell timeout/error, missing
    sysfs): callers must keep the current receivers instead of treating them
    as unplugged.
    """
    if os.name == "nt":
        script = (
            "$rtl=@(); $rsp=@(); $fobos=@(); $hackrf=@(); $b200=@(); "
            "Get-PnpDevice -PresentOnly -ErrorAction SilentlyContinue | "
            "Where-Object { $_.InstanceId -notmatch '&MI_' } | ForEach-Object { "
            "  if ($_.InstanceId -match 'VID_0BDA&PID_(2832|2838|2880)') { $rtl += $_.InstanceId } "
            "  elseif ($_.InstanceId -match 'VID_1DF7') { $rsp += $_.InstanceId } "
            "  elseif ($_.InstanceId -match 'VID_16D0&PID_132E') { $fobos += $_.InstanceId } "
            "  elseif ($_.InstanceId -match 'VID_1D50&PID_(6089|604B|CC15)') { $hackrf += $_.InstanceId } "
            "  elseif ($_.InstanceId -match 'VID_2500') { $b200 += $_.InstanceId } "
            "}; "
            "'RTL=' + (($rtl | Sort-Object -Unique) -join ';'); "
            "'RSP=' + (($rsp | Sort-Object -Unique) -join ';'); "
            "'FOBOS=' + (($fobos | Sort-Object -Unique) -join ';'); "
            "'HACKRF=' + (($hackrf | Sort-Object -Unique) -join ';'); "
            "'B200=' + (($b200 | Sort-Object -Unique) -join ';')"
        )
        try:
            kwargs: dict = {"capture_output": True, "text": True, "timeout": 6}
            if hasattr(subprocess, "CREATE_NO_WINDOW"):
                kwargs["creationflags"] = subprocess.CREATE_NO_WINDOW
            res = subprocess.run(
                ["powershell", "-NoProfile", "-NonInteractive", "-Command", script],
                **kwargs,
            )
            if res.returncode != 0:
                return None
            rtl = rsp = fobos = hackrf = b200 = 0
            parsed = 0
            for line in str(res.stdout or "").splitlines():
                if line.startswith("RTL="):
                    rtl = len([x for x in line[4:].strip().split(";") if x.strip()])
                    parsed += 1
                elif line.startswith("RSP="):
                    rsp = len([x for x in line[4:].strip().split(";") if x.strip()])
                    parsed += 1
                elif line.startswith("FOBOS="):
                    fobos = len([x for x in line[6:].strip().split(";") if x.strip()])
                    parsed += 1
                elif line.startswith("HACKRF="):
                    hackrf = len([x for x in line[7:].strip().split(";") if x.strip()])
                    parsed += 1
                elif line.startswith("B200="):
                    b200 = len([x for x in line[5:].strip().split(";") if x.strip()])
                    parsed += 1
            if parsed < 5:
                return None
            return rtl, rsp, fobos, hackrf, b200
        except Exception as exc:  # noqa: BLE001
            log.debug("USB PnP enumeration failed: %s", exc)
            return None
    base = Path("/sys/bus/usb/devices")
    if base.exists():
        rtl = rsp = fobos = hackrf = b200 = 0
        try:
            for entry in base.iterdir():
                try:
                    vid = (entry / "idVendor").read_text().strip().lower()
                    pid = (entry / "idProduct").read_text().strip().lower()
                except OSError:
                    continue
                if vid == "0bda" and pid in _RTL_PIDS:
                    rtl += 1
                elif vid == "1df7":
                    rsp += 1
                elif vid == "16d0" and pid == "132e":
                    fobos += 1
                elif vid == "1d50" and pid in _HACKRF_PIDS:
                    hackrf += 1
                elif vid in _B200_VIDS:
                    b200 += 1
        except Exception:  # noqa: BLE001
            return None
        return rtl, rsp, fobos, hackrf, b200
    return None


def parse_rtl_endpoints(raw: str | None) -> list[tuple[str, int]]:
    """Parse ``host:port,host:port`` endpoint lists (also shorthand ``1234``)."""
    result: list[tuple[str, int]] = []
    seen: set[tuple[str, int]] = set()
    for token in re.split(r"[,;\s]+", str(raw or "").strip()):
        token = token.strip()
        if not token or token.startswith("#"):
            continue
        host = "127.0.0.1"
        port_text = token
        if ":" in token:
            host, _, port_text = token.rpartition(":")
            host = host.strip() or "127.0.0.1"
        try:
            port = int(port_text)
        except ValueError:
            continue
        if not (1 <= port <= 65535):
            continue
        key = (host, port)
        if key in seen:
            continue
        seen.add(key)
        result.append(key)
    return result


def _read_rtl_endpoints_file(path: Path) -> list[tuple[str, int]] | None:
    """Endpoint list from the Android USB layer; None when the file is missing."""
    try:
        text = path.read_text("utf-8")
    except OSError:
        return None
    return parse_rtl_endpoints(text)


def _free_port(start: int, used: set[int]) -> int:
    for port in range(max(1024, start), min(65535, max(1024, start) + 200)):
        if port in used:
            continue
        with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as sock:
            try:
                sock.bind((LOCAL_HOST, port))
            except OSError:
                continue
            used.add(port)
            return port
    raise RuntimeError("no free local port for rtl_tcp")


def _spawn_rtl(exe: Path, index: int, port: int) -> subprocess.Popen | None:
    args = [
        str(exe),
        "-a", LOCAL_HOST,
        "-p", str(port),
        "-d", str(index),
    ]
    kwargs: dict = {
        "cwd": str(exe.parent),
        "stdin": subprocess.DEVNULL,
        "stdout": subprocess.DEVNULL,
        "stderr": subprocess.DEVNULL,
    }
    if os.name == "nt" and hasattr(subprocess, "CREATE_NO_WINDOW"):
        kwargs["creationflags"] = subprocess.CREATE_NO_WINDOW
    try:
        return subprocess.Popen(args, **kwargs)
    except Exception as exc:  # noqa: BLE001
        log.debug("cannot start %s: %s", exe, exc)
        return None


async def _rtl_alive(proc: subprocess.Popen, timeout: float = 0.8) -> bool:
    """Wait briefly for rtl_tcp to fail on a missing dongle.

    Do NOT connect here: the Windows rtl_tcp build serves a single client
    and stays stuck after a probe connection closes, so the first real
    connection must be made by RtltcpDevice.
    """
    loop = asyncio.get_running_loop()
    deadline = loop.time() + timeout
    while loop.time() < deadline:
        if proc.poll() is not None:
            return False
        await asyncio.sleep(0.05)
    return proc.poll() is None


def _kill_process(proc: subprocess.Popen | None) -> None:
    if proc is None:
        return
    try:
        if proc.poll() is None:
            proc.terminate()
            try:
                proc.wait(timeout=1.0)
            except subprocess.TimeoutExpired:
                proc.kill()
                proc.wait(timeout=1.0)
    except Exception:  # noqa: BLE001
        pass


@dataclasses.dataclass
class _RtlEntry:
    index: int
    port: int
    process: subprocess.Popen | None = None
    last_start: float = 0.0


class RtlProcessManager:
    """Owns the local rtl_tcp processes started for automatic discovery."""

    def __init__(self) -> None:
        self.entries: list[_RtlEntry] = []
        self._exe: Path | None = None
        self._monitor: asyncio.Task | None = None
        self._closing = False

    def endpoints(self) -> list[tuple[str, int, int]]:
        return [(LOCAL_HOST, entry.port, entry.index) for entry in self.entries]

    async def restart_index(self, index: int) -> None:
        """Kill a live-but-stuck rtl_tcp so the monitor spawns it fresh."""
        if self._closing:
            return
        entry = next((e for e in self.entries if e.index == index), None)
        if entry is None:
            return
        proc, entry.process = entry.process, None
        if proc is None:
            return
        entry.last_start = time.monotonic()
        await asyncio.to_thread(_kill_process, proc)
        # Allow the monitor to respawn on its next tick.
        entry.last_start = 0.0
        log.info("auto: restarting rtl_tcp for RTL-SDR #%d after stream failure", index)

    async def sync_new(self, rtl_count: int | None = None) -> list[tuple[str, int, int]]:
        """Detect RTL-SDR dongles plugged in after startup and start rtl_tcp."""
        if self._closing:
            return []
        if self._exe is None:
            self._exe = find_rtl_tcp_exe()
        exe = self._exe
        if exe is None:
            return []
        count = rtl_count if rtl_count is not None else await asyncio.to_thread(_enumerate_rtl_count)
        if not count:
            return []
        existing = {entry.index for entry in self.entries}
        used = {entry.port for entry in self.entries}
        base = int(getattr(config, "RTL_TCP_PORT", 1234) or 1234)
        added: list[tuple[str, int, int]] = []
        for index in range(min(int(count), MAX_RTL_DEVICES)):
            if index in existing:
                continue
            try:
                port = _free_port(base + index, used)
            except RuntimeError as exc:
                log.warning("auto: %s", exc)
                break
            proc = _spawn_rtl(exe, index, port)
            entry = _RtlEntry(index=index, port=port, process=proc, last_start=time.monotonic())
            if proc is not None and await _rtl_alive(proc, timeout=0.8):
                log.info("auto: hot-plug rtl_tcp for RTL-SDR #%d on %s:%d", index, LOCAL_HOST, port)
            else:
                _kill_process(proc)
                entry.process = None
            self.entries.append(entry)
            added.append((LOCAL_HOST, port, index))
        if self.entries and self._monitor is None:
            self._closing = False
            self._monitor = asyncio.create_task(self._monitor_loop(), name="rtl-monitor")
        return added

    async def start(self) -> list[tuple[str, int, int]]:
        if not config.AUTO_RTL_TCP:
            log.info("auto: rtl_tcp auto-start disabled")
            return []
        base = int(getattr(config, "RTL_TCP_PORT", 1234) or 1234)
        count = await asyncio.to_thread(_enumerate_rtl_count)
        if count is not None:
            log.info("auto: detected %d RTL-SDR dongle(s)", int(count))
        exe = find_rtl_tcp_exe()
        used: set[int] = set()
        if exe is None:
            if count:
                # Report the dongles as detected (and waiting for rtl_tcp)
                # instead of silently falling back to the demo receiver.
                log.warning("auto: rtl_tcp executable not found for %d RTL-SDR dongle(s)", int(count))
                for index in range(min(int(count), MAX_RTL_DEVICES)):
                    try:
                        port = _free_port(base + index, used)
                    except RuntimeError as exc:
                        log.warning("auto: %s", exc)
                        break
                    self.entries.append(_RtlEntry(
                        index=index, port=port, process=None, last_start=time.monotonic()
                    ))
            else:
                log.info("auto: rtl_tcp executable not found; skipping RTL-SDR auto-start")
            return self.endpoints()
        self._exe = exe
        if count is None:
            # No enumeration support: probe device indexes until one fails.
            indices = list(range(MAX_RTL_DEVICES))
            probe = True
            log.debug("auto: RTL-SDR enumeration unavailable, probing rtl_tcp")
        else:
            indices = list(range(min(int(count), MAX_RTL_DEVICES)))
            probe = False
        for index in indices:
            if self._closing:
                break
            try:
                port = _free_port(base + index, used)
            except RuntimeError as exc:
                log.warning("auto: %s", exc)
                break
            if self._closing:
                break
            proc = _spawn_rtl(exe, index, port)
            entry = _RtlEntry(index=index, port=port, process=proc, last_start=time.monotonic())
            if proc is not None and await _rtl_alive(proc, timeout=0.8):
                self.entries.append(entry)
                log.info("auto: rtl_tcp for RTL-SDR #%d on %s:%d", index, LOCAL_HOST, port)
            else:
                _kill_process(proc)
                log.debug("auto: rtl_tcp #%d did not start", index)
                if probe:
                    break
                # Enumeration saw the dongle; keep its slot so the monitor can
                # bring rtl_tcp up once the USB device/driver becomes ready.
                entry.process = None
                self.entries.append(entry)
        if self.entries and self._exe is not None:
            self._closing = False
            self._monitor = asyncio.create_task(self._monitor_loop(), name="rtl-monitor")
        return self.endpoints()

    async def _monitor_loop(self) -> None:
        while not self._closing:
            await asyncio.sleep(1.0)
            if self._closing:
                return
            now = time.monotonic()
            for entry in self.entries:
                if self._closing:
                    return
                alive = entry.process is not None and entry.process.poll() is None
                if alive or now - entry.last_start < 3.0 or self._exe is None:
                    continue
                entry.last_start = now
                proc = _spawn_rtl(self._exe, entry.index, entry.port)
                try:
                    ready = proc is not None and await _rtl_alive(proc, timeout=0.8)
                except asyncio.CancelledError:
                    _kill_process(proc)
                    raise
                if ready:
                    entry.process = proc
                    log.info("auto: rtl_tcp for RTL-SDR #%d restarted on port %d", entry.index, entry.port)
                else:
                    _kill_process(proc)
                    entry.process = None

    async def close(self) -> None:
        self._closing = True
        monitor, self._monitor = self._monitor, None
        if monitor is not None:
            monitor.cancel()
            with contextlib.suppress(asyncio.CancelledError, Exception):
                await monitor
        for entry in self.entries:
            proc, entry.process = entry.process, None
            if proc is not None:
                await asyncio.to_thread(_kill_process, proc)
        self.entries = []


# ---------------------------------------------------------------------------
# appearance/disappearance watcher for already-running auto servers
# ---------------------------------------------------------------------------
class AutoDiscovery:
    """Polls for newly plugged receivers and adds them to a running MultiDevice."""

    def __init__(self, device: MultiDevice, manager: RtlProcessManager) -> None:
        self.device = device
        self.manager = manager
        self._task: asyncio.Task | None = None
        self._closing = False
        self._rtl_indices = {entry.index for entry in manager.entries}
        # Use the direct librtlsdr path for hot-plugged RTL-SDRs whenever the
        # library is available, even if no RTL dongle was attached at startup
        # (the old check only looked at existing slots and then sent a newly
        # plugged RTL to the legacy rtl_tcp helper, so it never appeared).
        self._direct_rtl = any(
            str(getattr(getattr(s.device, "info", None), "driver", "") or "") == "rtlsdr"
            for s in device.slots
        ) or bool(library_path())
        self._extra_rsp = 0
        self._extra_fobos = 0
        self._extra_hackrf = 0
        self._extra_b200 = 0
        self._missing: dict[str, int] = {}
        self._replug_at: dict[str, float] = {}
        self._scan_tick = 0

    async def _prune_stale(self, driver: str, keep_ids: set[str]) -> None:
        """Remove slots of *driver* whose id vanished on two scans in a row."""
        to_remove: list[tuple[str, str]] = []
        for slot in list(self.device.slots):
            info = slot.device.info
            if str(getattr(info, "driver", "") or "").lower() != driver:
                continue
            dev_id = str(info.id)
            if dev_id in keep_ids:
                self._missing.pop(dev_id, None)
                continue
            misses = self._missing.get(dev_id, 0) + 1
            if misses >= 2:
                self._missing.pop(dev_id, None)
                to_remove.append((dev_id, str(getattr(info, "name", dev_id))))
            else:
                self._missing[dev_id] = misses
        for dev_id, name in to_remove:
            if await self.device.remove_device(dev_id):
                log.info("auto: removed stale %s (%s)", name, driver)

    def start(self) -> None:
        if self._task is None:
            self._closing = False
            self._task = asyncio.create_task(self._loop(), name="auto-hotplug")

    async def close(self) -> None:
        self._closing = True
        task, self._task = self._task, None
        if task is not None:
            task.cancel()
            with contextlib.suppress(asyncio.CancelledError, Exception):
                await task
        await self.manager.close()

    async def _loop(self) -> None:
        while not self._closing:
            await asyncio.sleep(2.0)
            if self._closing:
                return
            if getattr(self.device, "_closed", False) and self.device.slots:
                # Engine is between close/reopen; keep watching.  With zero
                # slots the engine cannot open yet, so keep scanning for the
                # first hot-plugged receiver.
                continue
            try:
                await self._scan_once()
            except asyncio.CancelledError:
                raise
            except Exception:  # noqa: BLE001
                log.exception("auto: hot-plug scan failed")

    async def _scan_once(self) -> None:
        counts = await asyncio.to_thread(_enumerate_usb_counts)
        if counts is None:
            # Enumeration failed: do not prune live receivers.
            return
        counts = tuple(counts)
        if len(counts) >= 5:
            rtl_usb, rsp_usb, fobos_usb, hackrf_usb, b200_usb = counts[:5]
        else:
            rtl_usb, rsp_usb, fobos_usb, hackrf_usb = counts[:4]
            b200_usb = 0
        tick = self._scan_tick
        self._scan_tick += 1
        # --- RTL-SDR dongles: add new indices, remove missing ones --------
        if self._direct_rtl:
            rtl_slots = [
                s for s in self.device.slots
                if str(getattr(s.device.info, "driver", "") or "") == "rtlsdr"
            ]
            wanted = min(int(rtl_usb or 0), MAX_RTL_DEVICES)
            used = {
                int(getattr(s.device, "_index", -1)) for s in rtl_slots
            }
            for index in range(wanted):
                if index in used:
                    continue
                dev = RtlSdrDevice(
                    dev_id=f"rtlsdr{index}",
                    index=index,
                    sample_rate=config.RTL_SAMPLE_RATE,
                    gain=config.RTL_GAIN,
                )
                if await self.device.add_device(dev):
                    used.add(index)
                    log.info("auto: hot-added %s", dev.info.name)
            await self._prune_stale("rtlsdr", {f"rtlsdr{i}" for i in range(wanted)})
        else:
            new_rtl = await self.manager.sync_new(rtl_count=rtl_usb)
            for host, port, index in new_rtl:
                if index in self._rtl_indices:
                    continue
                self._rtl_indices.add(index)
                rtl = _make_rtl_device(self.manager, host, port, index)
                if await self.device.add_device(rtl):
                    log.info("auto: hot-added %s", rtl.info.name)
                else:
                    with contextlib.suppress(Exception):
                        await rtl.close()

        await self._scan_sdrplay_once(rsp_usb, tick)
        await self._scan_fobos_once(fobos_usb, tick)
        await self._scan_hackrf_once(hackrf_usb, tick)
        await self._scan_b200_once(b200_usb, tick)

    async def _maybe_recreate_disconnected(self, dev_id: str) -> bool:
        """After a USB replug the old handle can stay in LIBUSB_ERROR_ACCESS.

        Replace the stale device object with a fresh one once every few
        seconds so a replugged dongle recovers without a server restart.
        """
        slot = next(
            (s for s in self.device.slots if str(s.device.info.id) == str(dev_id)),
            None,
        )
        if slot is None:
            return False
        if bool(getattr(slot, "connected", False)):
            return False
        # Only recreate after an actual failed open/stream (not a freshly
        # created slot that is simply still connecting for the first time).
        if not str(getattr(slot, "error", "") or "").strip():
            return False
        now = time.monotonic()
        last = self._replug_at.get(str(dev_id), 0.0)
        if now - last < 4.0:
            return False
        self._replug_at[str(dev_id)] = now
        try:
            removed = await self.device.remove_device(str(dev_id))
        except Exception:  # noqa: BLE001
            removed = False
        if removed:
            log.info("auto: recreating disconnected %s after USB replug", dev_id)
        return bool(removed)

    async def _remove_placeholders(self, driver: str, prefixes: tuple[str, ...]) -> None:
        """Remove waiting placeholders immediately when real ids are known."""
        ids: list[str] = []
        for slot in list(self.device.slots):
            info = slot.device.info
            dev_id = str(getattr(info, "id", "") or "")
            if str(getattr(info, "driver", "") or "").lower() == driver and dev_id.startswith(prefixes):
                ids.append(dev_id)
        for dev_id in ids:
            if await self.device.remove_device(dev_id):
                log.info("auto: removed waiting %s slot %s", driver, dev_id)

    def _fresh_wait_id(self, prefix: str, counter_name: str, ids: set[str]) -> str:
        while True:
            n = int(getattr(self, counter_name)) + 1
            setattr(self, counter_name, n)
            dev_id = f"{prefix}{n}"
            if dev_id not in ids:
                ids.add(dev_id)
                return dev_id

    async def _scan_sdrplay_once(self, usb_count: int, tick: int) -> None:
        """Reconcile SDRplay slots with the API list and USB PnP count."""
        def slots_of() -> list:
            return [
                s for s in self.device.slots
                if str(s.device.info.driver or "").lower() == "sdrplay"
            ]

        def is_wait(dev_id: str) -> bool:
            return dev_id.startswith(("sdrplay-wait", "sdrplay-extra"))

        slots = slots_of()
        if int(usb_count) == 0:
            await self._prune_stale("sdrplay", set())
            return
        if any(is_wait(str(s.device.info.id)) for s in slots) and any(
            not is_wait(str(s.device.info.id)) for s in slots
        ):
            await self._remove_placeholders("sdrplay", ("sdrplay-wait", "sdrplay-extra"))
            slots = slots_of()
        # Never poke the SDRplay API while every receiver is already
        # streaming with the expected USB count: only reconcile when the
        # count changed, a placeholder waits, or a slot dropped out.
        any_wait = any(is_wait(str(s.device.info.id)) for s in slots)
        any_down = any(not bool(getattr(s, "connected", False)) for s in slots)
        count_changed = len(slots) != int(usb_count)
        if not any_wait and not any_down and not count_changed:
            for s in slots:
                self._missing.pop(str(s.device.info.id), None)
            return
        api_items = await asyncio.to_thread(list_sdrplay_devices)
        keep: set[str] = set()
        if api_items:
            await self._remove_placeholders("sdrplay", ("sdrplay-wait", "sdrplay-extra"))
            existing_ids = {
                str(s.device.info.id)
                for s in slots_of()
                if not is_wait(str(s.device.info.id))
            }
            for item in api_items:
                serial = str(item.get("serial") or "").strip()
                if not serial:
                    continue
                dev_id = f"sdrplay-{serial}"
                keep.add(dev_id)
                if dev_id in existing_ids:
                    continue
                dev = _make_sdrplay(serial=serial, dev_id=dev_id)
                if await self.device.add_device(dev):
                    existing_ids.add(dev_id)
                    log.info("auto: hot-added %s", dev.info.name)
        else:
            # API list unavailable/busy: never prune live slots blindly.
            keep.update(str(s.device.info.id) for s in slots)
        ids = {str(s.device.info.id) for s in slots_of()}
        deficit = max(0, min(int(usb_count) - len(ids), 8))
        for _ in range(deficit):
            dev_id = self._fresh_wait_id("sdrplay-wait", "_extra_rsp", ids)
            dev = _make_sdrplay(serial="", dev_id=dev_id)
            if await self.device.add_device(dev):
                keep.add(dev_id)
                log.info("auto: hot-added %s (waiting for free RSP)", dev.info.name)
        await self._prune_stale("sdrplay", keep)

    async def _scan_fobos_once(self, usb_count: int, tick: int = 0) -> None:
        """Reconcile Fobos SDR slots with the devices actually attached."""
        def slots_of() -> list:
            return [
                s for s in self.device.slots
                if str(s.device.info.driver or "").lower() == "fobos"
            ]

        def is_wait(dev_id: str) -> bool:
            return dev_id.startswith("fobos-wait")

        slots = slots_of()
        if int(usb_count) == 0:
            await self._prune_stale("fobos", set())
            return
        if any(is_wait(str(s.device.info.id)) for s in slots) and any(
            not is_wait(str(s.device.info.id)) for s in slots
        ):
            await self._remove_placeholders("fobos", ("fobos-wait",))
            slots = slots_of()
        # Enumerating libusb while Fobos is streaming can drop the stream;
        # only reconcile when the count changed, a placeholder waits, or a
        # slot dropped out.
        any_wait = any(is_wait(str(s.device.info.id)) for s in slots)
        any_down = any(not bool(getattr(s, "connected", False)) for s in slots)
        count_changed = len(slots) != int(usb_count)
        if not any_wait and not any_down and not count_changed:
            for s in slots:
                self._missing.pop(str(s.device.info.id), None)
            return
        items = await asyncio.to_thread(list_fobos_devices)
        keep: set[str] = set()
        if items:
            await self._remove_placeholders("fobos", ("fobos-wait",))
            existing_ids = {
                str(s.device.info.id)
                for s in slots_of()
                if not is_wait(str(s.device.info.id))
            }
            for item in items:
                serial = str(item.get("serial") or "").strip()
                if not serial:
                    continue
                dev_id = f"fobos-{serial}"
                keep.add(dev_id)
                if dev_id in existing_ids:
                    if not await self._maybe_recreate_disconnected(dev_id):
                        continue
                    existing_ids.discard(dev_id)
                dev = _make_fobos(serial=serial, dev_id=dev_id)
                if await self.device.add_device(dev):
                    existing_ids.add(dev_id)
                    log.info("auto: hot-added %s", dev.info.name)
        else:
            keep.update(str(s.device.info.id) for s in slots)
            for slot in list(slots):
                dev_id = str(slot.device.info.id)
                if not is_wait(dev_id) and not bool(getattr(slot, "connected", False)):
                    if await self._maybe_recreate_disconnected(dev_id):
                        keep.discard(dev_id)
        ids = {str(s.device.info.id) for s in slots_of()}
        deficit = max(0, min(int(usb_count) - len(ids), 8))
        for _ in range(deficit):
            dev_id = self._fresh_wait_id("fobos-wait", "_extra_fobos", ids)
            dev = _make_fobos(serial="", dev_id=dev_id)
            if await self.device.add_device(dev):
                keep.add(dev_id)
                log.info("auto: hot-added %s (waiting for USB access)", dev.info.name)
        await self._prune_stale("fobos", keep)

    async def _scan_hackrf_once(self, usb_count: int, tick: int = 0) -> None:
        """Reconcile HackRF slots with the devices actually attached."""
        def slots_of() -> list:
            return [
                s for s in self.device.slots
                if str(s.device.info.driver or "").lower() == "hackrf"
            ]

        def is_wait(dev_id: str) -> bool:
            return dev_id.startswith("hackrf-wait")

        slots = slots_of()
        if int(usb_count) == 0:
            await self._prune_stale("hackrf", set())
            return
        if any(is_wait(str(s.device.info.id)) for s in slots) and any(
            not is_wait(str(s.device.info.id)) for s in slots
        ):
            await self._remove_placeholders("hackrf", ("hackrf-wait",))
            slots = slots_of()
        # libhackrf device enumeration while the receiver is streaming can
        # break the active USB transfers (Windows resets the device).  Only
        # enumerate when the USB count changed, a placeholder waits, or a
        # slot disconnected; a stable streaming receiver is left alone.
        any_wait = any(is_wait(str(s.device.info.id)) for s in slots)
        any_down = any(not bool(getattr(s, "connected", False)) for s in slots)
        count_changed = len(slots) != int(usb_count)
        if not any_wait and not any_down and not count_changed:
            for s in slots:
                self._missing.pop(str(s.device.info.id), None)
            return
        items = await asyncio.to_thread(list_hackrf_devices)
        keep: set[str] = set()
        if items:
            # Drop waiting placeholders at once: a placeholder with an empty
            # serial filter and a serial-specific slot would open the same
            # receiver and make it connect/disconnect in a loop.
            await self._remove_placeholders("hackrf", ("hackrf-wait",))
            existing_ids = {
                str(s.device.info.id)
                for s in slots_of()
                if not is_wait(str(s.device.info.id))
            }
            for item in items:
                serial = str(item.get("serial") or "").strip()
                dev_id = f"hackrf-{serial}" if serial else f"hackrf-{item.get('index', 0)}"
                keep.add(dev_id)
                if dev_id in existing_ids:
                    if not await self._maybe_recreate_disconnected(dev_id):
                        continue
                    existing_ids.discard(dev_id)
                dev = _make_hackrf(serial=serial, dev_id=dev_id)
                if await self.device.add_device(dev):
                    existing_ids.add(dev_id)
                    log.info("auto: hot-added %s", dev.info.name)
        else:
            keep.update(str(s.device.info.id) for s in slots)
            for slot in list(slots):
                dev_id = str(slot.device.info.id)
                if not is_wait(dev_id) and not bool(getattr(slot, "connected", False)):
                    if await self._maybe_recreate_disconnected(dev_id):
                        keep.discard(dev_id)
        ids = {str(s.device.info.id) for s in slots_of()}
        deficit = max(0, min(int(usb_count) - len(ids), 8))
        for _ in range(deficit):
            dev_id = self._fresh_wait_id("hackrf-wait", "_extra_hackrf", ids)
            dev = _make_hackrf(serial="", dev_id=dev_id)
            if await self.device.add_device(dev):
                keep.add(dev_id)
                log.info("auto: hot-added %s (waiting for USB access)", dev.info.name)
        await self._prune_stale("hackrf", keep)

    async def _scan_b200_once(self, usb_count: int, tick: int = 0) -> None:
        """Reconcile USRP B200-family slots with attached USB devices."""
        def slots_of() -> list:
            return [
                s for s in self.device.slots
                if str(s.device.info.driver or "").lower() == "b200"
            ]

        def is_wait(dev_id: str) -> bool:
            return dev_id.startswith("b200-wait")

        slots = slots_of()
        if int(usb_count) == 0:
            # Keep disconnected B200 slots: the slot pump retries the same
            # serial and the core waits for the receiver to be plugged back in.
            return
        if not slots:
            # UHD enumeration is authoritative for a first B200.  A single
            # stable placeholder is used only when UHD cannot see it yet
            # (firmware/FPGA load) or enumeration returns no devices at all.
            items = await asyncio.to_thread(list_b200_devices)
            seen: set[str] = set()
            added_any = False
            for item in items:
                serial = str(item.get("serial") or "").strip()
                index = item.get("index", len(seen))
                dev_id = f"b200-{serial}" if serial else f"b200-{index}"
                if dev_id in seen:
                    continue
                seen.add(dev_id)
                dev = _make_b200(serial=serial, dev_id=dev_id)
                if await self.device.add_device(dev):
                    added_any = True
                    log.info("auto: hot-added %s", dev.info.name)
            if not added_any and not items:
                dev_id = self._fresh_wait_id("b200-wait", "_extra_b200", seen)
                dev = _make_b200(serial="", dev_id=dev_id)
                if await self.device.add_device(dev):
                    log.info("auto: hot-added %s (waiting for UHD access)", dev.info.name)
            return

        # Never touch a B200 slot while its pump is opening / tuning /
        # reconnecting: UHD firmware+FPGA load takes seconds, and cancelling
        # the worker mid-open leaves another UHD stream fighting for the same
        # USB receiver.
        if any(not bool(getattr(s, "connected", False)) for s in slots):
            return

        real_slots = [s for s in slots if not is_wait(str(s.device.info.id))]
        real_ids = {str(s.device.info.id) for s in real_slots}
        if not real_ids:
            # A connected placeholder is already streaming; keep its id stable.
            return

        # All real slots are connected.  Remove a leftover connected duplicate
        # placeholder (safe: it is not mid-open); never recreate a new one.
        if any(is_wait(str(s.device.info.id)) for s in slots):
            await self._remove_placeholders("b200", ("b200-wait",))
            return

        for s in real_slots:
            self._missing.pop(str(s.device.info.id), None)
        if int(usb_count) <= len(real_ids):
            return

        # Windows PnP can report an extra/stale B200 right after a replug.
        # Only add slots for serials UHD actually reports as new; never create
        # a placeholder next to an already connected real slot.
        items = await asyncio.to_thread(list_b200_devices)
        seen = set(real_ids)
        for item in items:
            serial = str(item.get("serial") or "").strip()
            index = item.get("index", len(seen))
            dev_id = f"b200-{serial}" if serial else f"b200-{index}"
            if dev_id in seen:
                continue
            seen.add(dev_id)
            dev = _make_b200(serial=serial, dev_id=dev_id)
            if await self.device.add_device(dev):
                log.info("auto: hot-added %s", dev.info.name)

# ---------------------------------------------------------------------------
# Android: fixed endpoint list updated by the Kotlin USB layer
# ---------------------------------------------------------------------------
class AndroidEndpointWatcher:
    """Reconcile MultiDevice slots with ``rtl_endpoints.txt`` from Android.

    The Android app starts one local rtl_tcp-compatible stream per attached
    RTL-SDR and rewrites the endpoint file whenever a dongle is attached or
    detached.  This watcher adds/removes receivers without restarting the
    Python server, so the panorama grows/shrinks just like on desktop.
    """

    def __init__(self, device: MultiDevice, endpoint_file: Path) -> None:
        self.device = device
        self.path = Path(endpoint_file)
        self._task: asyncio.Task | None = None
        self._closing = False
        self._endpoints: dict[str, str] = {}
        for slot in device.slots:
            key = str(getattr(slot.device, "_rtl_endpoint", "") or "")
            if key:
                self._endpoints[key] = str(slot.device.info.id)

    def start(self) -> None:
        if self._task is None and str(self.path):
            self._closing = False
            self._task = asyncio.create_task(self._loop(), name="android-endpoints")

    async def close(self) -> None:
        self._closing = True
        task, self._task = self._task, None
        if task is not None:
            task.cancel()
            with contextlib.suppress(asyncio.CancelledError, Exception):
                await task

    async def _loop(self) -> None:
        while not self._closing:
            await asyncio.sleep(1.0)
            if self._closing:
                return
            try:
                await self._sync_once()
            except asyncio.CancelledError:
                raise
            except Exception:  # noqa: BLE001
                log.exception("android: endpoint reconcile failed")

    async def _sync_once(self) -> None:
        endpoints = await asyncio.to_thread(_read_rtl_endpoints_file, self.path)
        if endpoints is None:
            return
        wanted = {f"{host}:{port}": (host, port) for host, port in endpoints}
        if set(wanted) == set(self._endpoints):
            return

        # Remove receivers that are no longer in the endpoint file.
        for key, dev_id in list(self._endpoints.items()):
            if key in wanted and any(
                str(slot.device.info.id) == str(dev_id) for slot in self.device.slots
            ):
                continue
            self._endpoints.pop(key, None)
            with contextlib.suppress(Exception):
                await self.device.remove_device(dev_id)
            log.info("android: removed RTL-SDR endpoint %s", key)

        # Add newly attached receivers.
        for key, (host, port) in wanted.items():
            if key in self._endpoints:
                continue
            dev = _make_rtl_endpoint_device(host, port)
            if await self.device.add_device(dev):
                self._endpoints[key] = str(dev.info.id)
                log.info("android: hot-added RTL-SDR endpoint %s", key)
            else:
                with contextlib.suppress(Exception):
                    await dev.close()


# ---------------------------------------------------------------------------
# factories
# ---------------------------------------------------------------------------
def _rtl_gain_tenths() -> int | None:
    return int(round(config.RTL_GAIN * 10)) if config.RTL_GAIN is not None else None


def _make_sdrplay(serial: str = "", dev_id: str = "sdrplay0") -> SdrplayDevice:
    return SdrplayDevice(
        dev_id=dev_id,
        sample_rate=config.SDRPLAY_SAMPLE_RATE,
        gain=config.RTL_GAIN,
        serial=serial,
        ppm=config.SDRPLAY_PPM,
    )


def _make_fobos(serial: str = "", dev_id: str = "fobos0") -> FobosDevice:
    return FobosDevice(
        dev_id=dev_id,
        sample_rate=config.FOBOS_SAMPLE_RATE,
        gain=config.RTL_GAIN,
        serial=serial,
    )


def _make_hackrf(serial: str = "", dev_id: str = "hackrf0") -> HackrfDevice:
    return HackrfDevice(
        dev_id=dev_id,
        sample_rate=config.HACKRF_SAMPLE_RATE,
        gain=config.RTL_GAIN,
        serial=serial,
    )


def _make_b200(serial: str = "", dev_id: str = "b2000") -> B200Device:
    return B200Device(
        dev_id=dev_id,
        sample_rate=config.B200_SAMPLE_RATE,
        gain=config.RTL_GAIN,
        serial=serial,
        antenna=config.B200_ANTENNA,
        args=config.b200_effective_args(),
    )


def _make_rtl_endpoint_device(host: str, port: int) -> RtltcpDevice:
    rtl = RtltcpDevice(
        host,
        port,
        dev_id=f"rtl{port}",
        sample_rate=config.RTL_SAMPLE_RATE,
        gain=_rtl_gain_tenths(),
    )
    rtl._rtl_endpoint = f"{host}:{port}"  # type: ignore[attr-defined]
    return rtl


async def _build_rtl_endpoints(
    endpoints: list[tuple[str, int]], endpoint_file: str = ""
) -> tuple[SdrDevice, AndroidEndpointWatcher | None]:
    devices: list[SdrDevice] = [
        _make_rtl_endpoint_device(host, port) for host, port in endpoints
    ]
    if not devices:
        devices.append(_make_rtl_endpoint_device(config.RTL_TCP_HOST, config.RTL_TCP_PORT))
    multi = MultiDevice(devices)
    watcher = AndroidEndpointWatcher(multi, Path(endpoint_file)) if endpoint_file else None
    if watcher is not None:
        watcher.start()
    log.info(
        "using %d RTL-SDR endpoint(s): %s",
        len(devices),
        ", ".join(f"{host}:{port}" for host, port in endpoints),
    )
    return multi, watcher


def _make_rtl_device(manager: RtlProcessManager, host: str, port: int, index: int) -> RtltcpDevice:
    rtl = RtltcpDevice(
        host,
        port,
        dev_id=f"rtl{index}",
        sample_rate=config.RTL_SAMPLE_RATE,
        gain=_rtl_gain_tenths(),
    )

    def _restart_source(rtl_index: int = index) -> None:
        if manager._closing:
            return
        with contextlib.suppress(RuntimeError):
            asyncio.get_running_loop().create_task(manager.restart_index(rtl_index))

    rtl.restart_source = _restart_source
    return rtl


async def _build_auto() -> tuple[SdrDevice, AutoDiscovery | None]:
    manager = RtlProcessManager()
    candidates: list[SdrDevice] = []
    direct_rtl = False
    try:
        direct_count = await asyncio.to_thread(rtlsdr_direct_count)
    except Exception:  # noqa: BLE001
        direct_count = 0
    if direct_count > 0:
        for index in range(min(int(direct_count), MAX_RTL_DEVICES)):
            candidates.append(
                RtlSdrDevice(
                    dev_id=f"rtlsdr{index}",
                    index=index,
                    sample_rate=config.RTL_SAMPLE_RATE,
                    gain=config.RTL_GAIN,
                )
            )
        direct_rtl = True
        log.info("auto: using librtlsdr directly for %d RTL-SDR dongle(s)", direct_count)
    else:
        endpoints: list[tuple[str, int, int]] = []
        with contextlib.suppress(Exception):
            endpoints = await manager.start()
        for host, port, index in endpoints:
            candidates.append(_make_rtl_device(manager, host, port, index))

    api_items = await asyncio.to_thread(list_sdrplay_devices)
    for item in api_items:
        serial = str(item.get("serial") or "").strip()
        dev_id = f"sdrplay-{serial}" if serial else f"sdrplay-{item.get('index', 0)}"
        candidates.append(_make_sdrplay(serial=serial, dev_id=dev_id))

    # The SDRplay API can return no devices while another program (or a
    # previous server) holds the RSP.  PnP/sysfs still sees the USB hardware,
    # so keep a waiting receiver instead of silently switching to the demo.
    try:
        sdrplay_usb = await asyncio.to_thread(_enumerate_sdrplay_count)
    except Exception:  # noqa: BLE001
        sdrplay_usb = 0
    missing_rsp = max(0, int(sdrplay_usb) - len(api_items))
    for i in range(min(missing_rsp, 8)):
        candidates.append(_make_sdrplay(serial="", dev_id=f"sdrplay-wait{i}"))
    if missing_rsp:
        log.info(
            "auto: detected %d SDRplay RSP (%d busy/unavailable, will keep retrying)",
            int(sdrplay_usb), missing_rsp,
        )

    fobos_items = await asyncio.to_thread(list_fobos_devices)
    for item in fobos_items:
        serial = str(item.get("serial") or "").strip()
        index = item.get("index", len(candidates))
        dev_id = f"fobos-{serial}" if serial else f"fobos-{index}"
        candidates.append(_make_fobos(serial=serial, dev_id=dev_id))
    try:
        fobos_usb = await asyncio.to_thread(_enumerate_fobos_count)
    except Exception:  # noqa: BLE001
        fobos_usb = 0
    missing_fobos = max(0, int(fobos_usb) - len(fobos_items))
    for i in range(min(missing_fobos, 8)):
        candidates.append(_make_fobos(serial="", dev_id=f"fobos-wait{i}"))
    if missing_fobos:
        log.info(
            "auto: detected %d Fobos SDR (%d unavailable in libusb, will keep retrying)",
            int(fobos_usb), missing_fobos,
        )

    hackrf_items = await asyncio.to_thread(list_hackrf_devices)
    for item in hackrf_items:
        serial = str(item.get("serial") or "").strip()
        index = item.get("index", len(candidates))
        dev_id = f"hackrf-{serial}" if serial else f"hackrf-{index}"
        candidates.append(_make_hackrf(serial=serial, dev_id=dev_id))
    try:
        hackrf_usb = await asyncio.to_thread(_enumerate_hackrf_count)
    except Exception:  # noqa: BLE001
        hackrf_usb = 0
    missing_hackrf = max(0, int(hackrf_usb) - len(hackrf_items))
    for i in range(min(missing_hackrf, 8)):
        candidates.append(_make_hackrf(serial="", dev_id=f"hackrf-wait{i}"))
    if missing_hackrf:
        log.info(
            "auto: detected %d HackRF (%d unavailable in libusb, will keep retrying)",
            int(hackrf_usb), missing_hackrf,
        )

    b200_items = await asyncio.to_thread(list_b200_devices)
    b200_seen: set[str] = set()
    for item in b200_items:
        serial = str(item.get("serial") or "").strip()
        index = item.get("index", len(candidates))
        dev_id = f"b200-{serial}" if serial else f"b200-{index}"
        if dev_id in b200_seen:
            continue
        b200_seen.add(dev_id)
        candidates.append(_make_b200(serial=serial, dev_id=dev_id))
    try:
        b200_usb = await asyncio.to_thread(_enumerate_b200_count)
    except Exception:  # noqa: BLE001
        b200_usb = 0
    # Only use a placeholder when UHD sees no real B200 at all.  Windows PnP
    # can report an extra/stale entry right after a replug; adding a
    # placeholder next to a real slot makes both handles fight for the same
    # USB receiver (connect/drop loop).
    if not b200_items and int(b200_usb) > 0:
        candidates.append(_make_b200(serial="", dev_id="b200-wait0"))
        log.info(
            "auto: detected %d USRP B200-family (not enumerated by UHD, will keep retrying)",
            int(b200_usb),
        )

    if not candidates:
        # Auto mode waits for a receiver instead of silently switching to the
        # demo generator: the watcher hot-adds the first dongle plugged in
        # later (HackRF -> RTL-SDR swap, cable replug, etc.).
        log.info("auto: no SDR hardware found yet; waiting for hot-plug")
        multi = MultiDevice([])
        watcher = AutoDiscovery(multi, manager)
        watcher.start()
        return multi, watcher

    log.info(
        "auto: detected %d receiver(s): %s",
        len(candidates),
        ", ".join(f"{d.info.name} [{d.info.driver}]" for d in candidates),
    )

    # Always use MultiDevice in auto mode, even for one receiver: it behaves
    # as a normal single receiver while alone and can hot-add a second dongle
    # later without restarting the server.
    multi = MultiDevice(candidates)
    watcher = AutoDiscovery(multi, manager)
    watcher.start()
    return multi, watcher


async def create_devices(kind: str | None = None) -> tuple[SdrDevice, object | None]:
    """Build the active receiver (single device or multi-receiver panorama)."""
    kind = (kind or config.BACKEND).strip().lower()

    if kind == "mock":
        log.info("using mock SDR backend")
        device: SdrDevice = MockDevice()
        if config.RTL_GAIN is not None:
            await device.set_gain(config.RTL_GAIN)
        return device, None

    if kind == "sdrplay":
        device = _make_sdrplay()
        try:
            await device.open()
            log.info("connected to SDRplay API: %s", device.info.name)
        except Exception as exc:  # noqa: BLE001
            log.warning("SDRplay not available yet (%s); waiting for device", exc)
            with contextlib.suppress(Exception):
                await device.close()
        return device, None

    if kind == "fobos":
        device = _make_fobos()
        try:
            await device.open()
            log.info("connected to Fobos SDR: %s", device.info.name)
        except Exception as exc:  # noqa: BLE001
            log.warning("Fobos not available yet (%s); waiting for device", exc)
            with contextlib.suppress(Exception):
                await device.close()
        return device, None

    if kind == "hackrf":
        device = _make_hackrf()
        try:
            await device.open()
            log.info("connected to HackRF: %s", device.info.name)
        except Exception as exc:  # noqa: BLE001
            log.warning("HackRF not available yet (%s); waiting for device", exc)
            with contextlib.suppress(Exception):
                await device.close()
        return device, None

    if kind == "b200" or kind == "uhd":
        device = _make_b200()
        try:
            await device.open()
            log.info("connected to UHD USRP: %s", device.info.name)
        except Exception as exc:  # noqa: BLE001
            log.warning("USRP B200mini not available yet (%s); waiting for device", exc)
            with contextlib.suppress(Exception):
                await device.close()
        return device, None

    if kind == "rtltcp":
        # Android (and manual multi-endpoint setups) pass a list of local
        # rtl_tcp endpoints.  This always creates a MultiDevice, even for a
        # single endpoint, so a later USB attach can grow the panorama without
        # restarting the Python server; the Android endpoint watcher reconciles
        # slots from rtl_endpoints.txt.
        if config.RTL_TCP_ENDPOINTS:
            endpoints = parse_rtl_endpoints(config.RTL_TCP_ENDPOINTS)
            endpoint_file = getattr(config, "RTL_TCP_ENDPOINTS_FILE", "") or ""
            if endpoint_file:
                file_endpoints = await asyncio.to_thread(
                    _read_rtl_endpoints_file, Path(endpoint_file)
                )
                if file_endpoints:
                    endpoints = file_endpoints
            if not endpoints:
                endpoints = [(config.RTL_TCP_HOST, config.RTL_TCP_PORT)]
            return await _build_rtl_endpoints(endpoints, endpoint_file)
        device = RtltcpDevice(
            config.RTL_TCP_HOST,
            config.RTL_TCP_PORT,
            sample_rate=config.RTL_SAMPLE_RATE,
            gain=_rtl_gain_tenths(),
        )
        try:
            await device.open()
            log.info("connected to rtl_tcp at %s:%s", config.RTL_TCP_HOST, config.RTL_TCP_PORT)
        except Exception as exc:  # noqa: BLE001
            log.warning("rtl_tcp not available yet (%s); waiting for dongle", exc)
            with contextlib.suppress(Exception):
                await device.close()
        return device, None

    # auto / multi: discover and use every connected receiver.
    return await _build_auto()
