# SPDX-License-Identifier: GPL-3.0-or-later
"""Ettus/NI USRP B200mini backend through the sdrscan-uhd-bridge helper.

UHD is a C++ library and B200mini streaming requires its multi_usrp /
rx_streamer API, so the native helper process owns the UHD device and exposes
a small local control channel plus a framed little-endian sc16 IQ stream.
The same bridge can be reused by the Rust core later; this module only speaks
the documented line/TCP protocol.
"""
from __future__ import annotations

import asyncio
import contextlib
import ctypes
import logging
import math
import os
import queue
import shutil
import socket
import struct
import subprocess
import sys
import threading
import time
from collections import deque
from pathlib import Path

import numpy as np

from .. import config
from ..models import SdrInfo
from .base import run_dsp_thread
from .rtltcp import RtltcpDevice, _fast_dsp

log = logging.getLogger(__name__)

B200_MIN_RATE = 1_000_000
B200_HW_MAX_RATE = 56_000_000


def _b200_max_rate() -> int:
    """Full B200mini host sample-rate range (1–56 MS/s).

    UHD can overflow above ~20 MS/s sc16 on weak USB 3.0 cables/ports (audio
    clicks, stretched waterfall).  The default keeps all rates available;
    SDRSCAN_B200_MAX_RATE can lower (or restore) the limit for a specific link.
    """
    raw = os.environ.get("SDRSCAN_B200_MAX_RATE", "").strip()
    try:
        value = int(raw) if raw else B200_HW_MAX_RATE
    except ValueError:
        value = B200_HW_MAX_RATE
    return max(B200_MIN_RATE, min(B200_HW_MAX_RATE, value))


B200_MAX_RATE = _b200_max_rate()
B200_DEFAULT_RATE = 8_000_000
B200_MIN_FREQ = 70_000_000
B200_MAX_FREQ = 6_000_000_000
B200_MIN_GAIN = 0.0
B200_MAX_GAIN = 76.0
B200_DEFAULT_GAIN = 40.0
B200_FILTER_MIN = 200_000
B200_FILTER_MAX = 56_000_000
B200_FILTER_CHOICES = [
    200_000, 500_000, 1_000_000, 2_000_000, 4_000_000, 8_000_000,
    10_000_000, 16_000_000, 20_000_000, 25_000_000, 32_000_000,
    40_000_000, 50_000_000, 56_000_000,
]
_CHUNK_SECONDS = 0.016
_ADC_SCALE = 32768.0
_SPECTRUM_EVERY = 1
_SPECTRUM_MIN_INTERVAL = 0.056
# The bridge sends ordered frames from its own thread; keep several hundred
# milliseconds at 40-56 MS/s so a short DSP/GC stall does not drop audio.
_RX_QUEUE_LIMIT = 64 * 1024 * 1024
_FRAME_HEADER = struct.Struct("<4sIII")
_FRAME_MAGIC = b"UHDB"
_FRAME_FLAG_OVERFLOW = 1
_FRAME_FLAG_FATAL = 2

_bridge_missing_logged = False
B200_WIRE_FORMATS = ("sc16", "sc12", "sc8")
B200_NUM_RECV_FRAMES_OPTIONS = [16, 32, 64, 128, 256, 512, 1024]
B200_DEFAULT_WIRE_FORMAT = "sc12"
if os.name == "nt":
    # The bridge enables WinUSB RAW_IO and rounds receive transfers to a
    # 1024-byte packet boundary.  12280 -> 12288 B is the largest raw transfer
    # that works reliably on B200mini here (16360 -> 16384 gives one 4k packet
    # plus overflow).  64 queued frames sustain 50 MS/s sc12.
    B200_WINDOWS_MAX_RECV_FRAME_SIZE = 12280
    B200_RECV_FRAME_SIZE_OPTIONS = [8176, 12280]
    B200_DEFAULT_NUM_RECV_FRAMES = 64
    B200_DEFAULT_RECV_FRAME_SIZE = 12280
else:
    # Linux/macOS default to larger rings; high-rate stability on our stack
    # has not been verified on real hardware yet.
    B200_WINDOWS_MAX_RECV_FRAME_SIZE = 32768
    B200_RECV_FRAME_SIZE_OPTIONS = [8176, 16360, 16384]
    B200_DEFAULT_NUM_RECV_FRAMES = 256
    B200_DEFAULT_RECV_FRAME_SIZE = 16384
B200_CLOCK_SOURCES = ("internal", "external")
B200_TIME_SOURCES = ("internal", "external")
B200_MASTER_CLOCK_MIN = 5_000_000
B200_MASTER_CLOCK_MAX = 56_000_000
B200_MASTER_CLOCK_CHOICES = [5_000_000, 10_000_000, 16_000_000, 20_000_000,
                             32_000_000, 40_000_000, 50_000_000, 56_000_000]


def _parse_b200_args(
    args: str,
) -> tuple[str, int | None, int | None, int | None, str, str, str]:
    """Split managed UHD args (OTW format / USB buffers / clock) from extra args."""
    wire = B200_DEFAULT_WIRE_FORMAT
    frames: int | None = B200_DEFAULT_NUM_RECV_FRAMES
    frame_size: int | None = B200_DEFAULT_RECV_FRAME_SIZE
    master_clock: int | None = None
    clock_source = "internal"
    time_source = "internal"
    extra: list[str] = []
    for raw in str(args or "").replace(";", ",").split(","):
        token = raw.strip()
        if not token:
            continue
        key, sep, value = token.partition("=")
        key_low = key.strip().lower()
        value = value.strip() if sep else ""
        if key_low == "otw_format" and value.lower() in B200_WIRE_FORMATS:
            wire = value.lower()
        elif key_low == "num_recv_frames":
            try:
                parsed = int(round(float(value)))
                if 1 <= parsed <= 4096:
                    frames = parsed
            except ValueError:
                pass
        elif key_low == "recv_frame_size":
            try:
                parsed = int(round(float(value)))
                if 512 <= parsed <= 32768:
                    frame_size = min(parsed, B200_WINDOWS_MAX_RECV_FRAME_SIZE)
            except ValueError:
                pass
        elif key_low == "master_clock_rate":
            try:
                parsed = int(round(float(value)))
                if B200_MASTER_CLOCK_MIN <= parsed <= B200_MASTER_CLOCK_MAX:
                    master_clock = parsed
            except ValueError:
                pass
        elif key_low == "clock_source" and value.lower() in B200_CLOCK_SOURCES:
            clock_source = value.lower()
        elif key_low == "time_source" and value.lower() in B200_TIME_SOURCES:
            time_source = value.lower()
        else:
            extra.append(token)
    return wire, frames, frame_size, master_clock, clock_source, time_source, ",".join(extra)


def find_uhd_bridge() -> Path | None:
    """Locate sdrscan-uhd-bridge beside the server, in vendor tree or PATH."""
    names = ("sdrscan-uhd-bridge.exe",) if os.name == "nt" else ("sdrscan-uhd-bridge",)
    candidates: list[Path] = []
    raw = str(os.environ.get("SDRSCAN_UHD_BRIDGE", "") or "").strip().strip('"')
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
            Path("vendor") / "windows-uhd",
            Path("windows-uhd"),
            Path("native") / "uhd-bridge" / "build",
            Path("native") / "uhd-bridge" / "build" / "Release",
            Path("native") / "uhd-bridge",
            Path("server") / "bin",
            Path("bin"),
        ):
            for name in names:
                candidates.append(root / sub / name)
    for candidate in candidates:
        try:
            if candidate.is_file() and (os.name == "nt" or os.access(candidate, os.X_OK)):
                return candidate
        except OSError:
            continue
    for name in names:
        found = shutil.which(name)
        if found:
            return Path(found)
    return None


def _bridge_env(bridge_cmd: list[str]) -> dict[str, str]:
    """Prefer the UHD images bundled next to the bridge over a stale global env.

    A machine-level UHD_IMAGES_DIR (for example from a system UHD install
    without the B200 images) otherwise makes every bridge call fail with
    "Could not find usrp_b200_fw.hex" even though the server ships its own
    uhd-images directory.
    """
    env = os.environ.copy()
    bridge_path = Path(bridge_cmd[0]) if bridge_cmd else None
    bases: list[Path] = []
    if bridge_path is not None:
        bases.append(bridge_path.parent)
    for base in (config.SERVER_DIR, config.PROJECT_DIR):
        try:
            bases.append(Path(base))
        except (TypeError, ValueError):
            continue
    bases.extend([
        Path(sys.executable).resolve().parent,
        Path(__file__).resolve().parents[4] / "vendor" / "windows-uhd",
    ])
    seen: set[str] = set()
    for base in bases:
        for candidate in (base / "uhd-images", base / "windows-uhd" / "uhd-images",
                          base / "vendor" / "windows-uhd" / "uhd-images"):
            key = str(candidate).lower()
            if key in seen:
                continue
            seen.add(key)
            try:
                if (candidate / "usrp_b200_fw.hex").is_file() and (
                    (candidate / "usrp_b200mini_fpga.bin").is_file()
                    or (candidate / "usrp_b200mini_fpga.rpt").is_file()
                ):
                    env["UHD_IMAGES_DIR"] = str(candidate)
                    return env
            except OSError:
                continue
    return env


def _run_bridge_list(bridge_cmd: list[str]) -> list[dict]:
    try:
        kwargs: dict = {
            "capture_output": True,
            "text": True,
            "timeout": 8,
            "env": _bridge_env(bridge_cmd),
        }
        if os.name == "nt" and hasattr(subprocess, "CREATE_NO_WINDOW"):
            kwargs["creationflags"] = subprocess.CREATE_NO_WINDOW
        res = subprocess.run(bridge_cmd + ["--list"], **kwargs)
    except Exception as exc:  # noqa: BLE001
        log.debug("B200 UHD bridge enumeration failed: %s", exc)
        return []
    if res.returncode != 0:
        err = str(res.stderr or "").strip().splitlines()
        if err:
            log.debug("B200 UHD bridge --list failed: %s", err[-1])
        return []
    items: list[dict] = []
    for raw in str(res.stdout or "").splitlines():
        parts = [part.strip() for part in raw.split("\t")]
        if len(parts) < 2 or not any(parts):
            continue
        serial = parts[0]
        product = parts[1] if len(parts) > 1 else ""
        name = parts[2] if len(parts) > 2 and parts[2] else product
        items.append({
            "index": len(items),
            "serial": serial,
            "product": product,
            "name": name or "USRP",
        })
    return items


def list_b200_devices(bridge_cmd: list[str] | None = None) -> list[dict]:
    """Return USRP B200-family devices known to the UHD bridge."""
    global _bridge_missing_logged
    if bridge_cmd:
        return _run_bridge_list(list(bridge_cmd))
    bridge = find_uhd_bridge()
    if bridge is None:
        if not _bridge_missing_logged:
            log.info("UHD bridge not installed; USRP B200 support is unavailable")
            _bridge_missing_logged = True
        return []
    return _run_bridge_list([str(bridge)])


def _readline_with_timeout(stream, timeout: float) -> bytes:
    """Read one binary line from a pipe without hanging forever."""
    result: queue.Queue[bytes] = queue.Queue(maxsize=1)
    waiter = threading.Thread(target=lambda: result.put(stream.readline()), daemon=True)
    waiter.start()
    try:
        return result.get(timeout=timeout)
    except queue.Empty as exc:
        raise TimeoutError("UHD bridge did not respond in time") from exc


def _parse_state(text: str) -> dict[str, str]:
    out: dict[str, str] = {}
    for token in text.strip().split():
        if "=" in token:
            key, _, value = token.partition("=")
            out[key.strip().lower()] = value.strip()
    return out


class B200Device(RtltcpDevice):
    """USRP B200mini receiver via sdrscan-uhd-bridge (sc16 IQ)."""

    def __init__(
        self,
        dev_id: str = "b2000",
        sample_rate: int = B200_DEFAULT_RATE,
        gain: float | None = None,
        serial: str = "",
        antenna: str = "",
        args: str = "",
        bridge_cmd: list[str] | None = None,
    ) -> None:
        rate = max(B200_MIN_RATE, min(B200_MAX_RATE, int(sample_rate or B200_DEFAULT_RATE)))
        super().__init__("b200", 0, dev_id=dev_id, sample_rate=rate, gain=None)
        self.info = SdrInfo(
            id=dev_id,
            name="USRP B200mini",
            driver="b200",
            min_freq=B200_MIN_FREQ,
            max_freq=B200_MAX_FREQ,
            sample_rate=rate,
            tuner="USRP B200mini",
            max_sample_rate=B200_MAX_RATE,
            gain_db=round(float(gain), 1) if gain is not None else B200_DEFAULT_GAIN,
        )
        self._serial = str(serial or "").strip()
        self._antenna = str(antenna or "").strip()
        self._baseband_filter_hz: int | None = None
        (
            self._wire_format,
            self._num_recv_frames,
            self._recv_frame_size,
            self._master_clock_rate,
            self._clock_source,
            self._time_source,
            self._uhd_args,
        ) = _parse_b200_args(str(args or "").strip())
        self._bridge_cmd = list(bridge_cmd) if bridge_cmd else None
        try:
            self._gain_db = float(gain) if gain is not None else B200_DEFAULT_GAIN
        except (TypeError, ValueError):
            self._gain_db = B200_DEFAULT_GAIN
        if not math.isfinite(self._gain_db):
            self._gain_db = B200_DEFAULT_GAIN
        self._gain_db = max(B200_MIN_GAIN, min(B200_MAX_GAIN, self._gain_db))
        self._proc: subprocess.Popen | None = None
        self._ctrl_sock: socket.socket | None = None
        self._data_sock: socket.socket | None = None
        self._ctrl_lock = threading.Lock()
        self._rx_lock = threading.Lock()
        self._rx_frames: deque[tuple[bytes, int]] = deque()
        self._rx_bytes = 0
        self._rx_dropped = 0
        self._last_drop_log = 0.0
        self._stream_fail: str | None = None
        self._stream_event: asyncio.Event | None = None
        self._stream_loop: asyncio.AbstractEventLoop | None = None
        self._reader: threading.Thread | None = None
        self._stderr_lines: deque[str] = deque(maxlen=80)
        self._stderr_thread: threading.Thread | None = None
        self._closing = False
        self._opened = False
        self._overflow_count = 0
        self._last_overflow_log = 0.0
        self._input_iq_scale = 1.0
        self._spectrum_power_scale = 1.0
        self._spectrum_remove_segment_dc = True
        self._spectrum_emit_every = _SPECTRUM_EVERY
        self._spectrum_auto_min_interval = _SPECTRUM_MIN_INTERVAL
        self._spectrum_min_interval = _SPECTRUM_MIN_INTERVAL
        self._spectrum_chunk_index = 0
        self._last_spectrum_emit_ts = 0.0
        self.want_iq_cu8 = False
        self._wideband_iq = False
        self._raw_buf = bytearray()
        self._raw_flags = 0
        self._apply_rate_metadata(rate)

    # -- geometry / rate helpers ----------------------------------------
    def normalize_sample_rate(self, hz: int) -> int:
        try:
            value = int(round(float(hz)))
        except (TypeError, ValueError):
            value = self.sample_rate or B200_DEFAULT_RATE
        return max(B200_MIN_RATE, min(B200_MAX_RATE, value))

    def rate_for_bounds(self, hz: int) -> int:
        return self.normalize_sample_rate(hz)

    def _set_rate_sizes(self, rate: int) -> None:
        rate = max(B200_MIN_RATE, int(rate))
        samples = max(1024, int(round(rate * _CHUNK_SECONDS)))
        self._chunk_samples = samples
        self._chunk_bytes = samples * 4
        self._block = self._chunk_bytes

    def _apply_rate_metadata(self, rate: int) -> None:
        rate = self.normalize_sample_rate(rate)
        self.sample_rate = int(rate)
        self.info.sample_rate = int(rate)
        self.info.max_sample_rate = B200_MAX_RATE
        self.max_sample_rate = B200_MAX_RATE
        self._set_rate_sizes(rate)

    def _reset_iq_state(self) -> None:
        if hasattr(self, "_raw_buf"):
            self._raw_buf.clear()
        self._raw_flags = 0
        self._iq_tail = np.zeros(0, dtype=np.complex64)
        self._decim_tail = np.zeros(0, dtype=np.complex64)
        self._base_tail = np.zeros(0, dtype=np.float32)
        self._audio_tail = np.zeros(0, dtype=np.float32)
        self._mix_phase = 0.0
        self._mix_rot = None
        self._mix_key = None
        self._mix_rot_age = 0
        self._spectrum_chunk_index = 0
        self._last_spectrum_emit_ts = 0.0

    # -- optional controls ------------------------------------------------
    def set_iq_recording_enabled(self, enabled: bool) -> None:
        self.want_iq_cu8 = bool(enabled)

    def set_wideband_iq_enabled(self, enabled: bool) -> None:
        self._wideband_iq = bool(enabled)

    def set_spectrum_fps(self, fps) -> bool:
        text = str(fps if fps is not None else "").strip().lower()
        if text in ("", "auto", "0", "none", "off"):
            self._spectrum_emit_every = 1
            self._spectrum_min_interval = _SPECTRUM_MIN_INTERVAL
            return True
        try:
            value = float(text.replace(",", "."))
        except (TypeError, ValueError):
            return False
        if not math.isfinite(value) or value <= 0:
            return False
        value = max(1.0, min(60.0, value))
        self._spectrum_min_interval = max(0.010, 1.0 / value - 0.006)
        return True

    def gain_max_db(self) -> float:
        return float(B200_MAX_GAIN)

    def gain_profile(self) -> dict:
        choices = [float(db) for db in range(int(B200_MIN_GAIN), int(B200_MAX_GAIN) + 1)]
        return {
            "lna_db": round(float(self._gain_db), 1),
            "vga_db": 0.0,
            "amp": False,
            "lna_choices": choices,
            "vga_min": 0.0,
            "vga_max": 0.0,
            "vga_step": 1.0,
            "vga_supported": False,
            "amp_supported": False,
        }

    async def set_gain_profile(
        self,
        lna_db: float | None = None,
        vga_db: float | None = None,
        amp: bool | None = None,
    ) -> bool:
        del vga_db, amp  # B200mini has one RF gain stage and no RF amp switch.
        if lna_db is None:
            return True
        try:
            value = float(lna_db)
        except (TypeError, ValueError):
            return False
        if not math.isfinite(value):
            return False
        target = max(B200_MIN_GAIN, min(B200_MAX_GAIN, round(value)))
        return await self.set_gain(target)

    def _effective_uhd_args(self) -> str:
        tokens: list[str] = []
        if self._uhd_args:
            tokens.append(self._uhd_args)
        if self._wire_format and self._wire_format != "sc16":
            tokens.append(f"otw_format={self._wire_format}")
        if self._num_recv_frames is not None:
            tokens.append(f"num_recv_frames={int(self._num_recv_frames)}")
        if self._recv_frame_size is not None:
            tokens.append(f"recv_frame_size={int(self._recv_frame_size)}")
        if self._master_clock_rate is not None:
            tokens.append(f"master_clock_rate={int(self._master_clock_rate)}")
        if self._clock_source and self._clock_source != "internal":
            tokens.append(f"clock_source={self._clock_source}")
        if self._time_source and self._time_source != "internal":
            tokens.append(f"time_source={self._time_source}")
        return ",".join(tokens)

    def hardware_options(self) -> dict:
        return {
            "antenna": self._antenna,
            "antenna_supported": True,
            "antenna_options": ["TX/RX", "RX2"],
            "baseband_filter_hz": self._baseband_filter_hz,
            "baseband_filter_supported": True,
            "baseband_filter_choices": list(B200_FILTER_CHOICES),
            "wire_format": self._wire_format,
            "wire_format_supported": True,
            "wire_format_options": list(B200_WIRE_FORMATS),
            "num_recv_frames": self._num_recv_frames,
            "num_recv_frames_supported": True,
            "num_recv_frames_options": list(B200_NUM_RECV_FRAMES_OPTIONS),
            "recv_frame_size": self._recv_frame_size,
            "recv_frame_size_supported": True,
            "recv_frame_size_options": list(B200_RECV_FRAME_SIZE_OPTIONS),
            "master_clock_rate": self._master_clock_rate,
            "master_clock_rate_supported": True,
            "master_clock_rate_min": B200_MASTER_CLOCK_MIN,
            "master_clock_rate_max": B200_MASTER_CLOCK_MAX,
            "master_clock_rate_choices": list(B200_MASTER_CLOCK_CHOICES),
            "clock_source": self._clock_source,
            "clock_source_supported": True,
            "clock_source_options": list(B200_CLOCK_SOURCES),
            "time_source": self._time_source,
            "time_source_supported": True,
            "time_source_options": list(B200_TIME_SOURCES),
            "serial": self._serial,
            "max_sample_rate": B200_MAX_RATE,
        }

    async def _reopen_with_options(self) -> bool:
        """Reopen the UHD bridge so stream/USB options take effect."""
        if not self._opened:
            return True
        saved_freq = int(self._freq or 100_000_000)
        try:
            await self.close()
            self._freq = saved_freq
            await self.open()
            return True
        except Exception as exc:  # noqa: BLE001
            log.warning("B200 reopen after option change failed: %s", exc)
            return False

    async def set_hardware_option(self, key: str, value: object) -> bool:
        key = str(key or "").strip().lower()
        if key in ("antenna", "rx_antenna"):
            text = str(value or "").strip()
            if text not in ("TX/RX", "RX2"):
                return False
            if self._antenna == text:
                return True
            if self._opened:
                try:
                    actual = await asyncio.to_thread(self._set_antenna_sync, text)
                except Exception as exc:  # noqa: BLE001
                    log.warning("B200 antenna apply failed: %s", exc)
                    return False
                self._antenna = actual or text
            else:
                self._antenna = text
            return True
        if key in ("baseband_filter_hz", "bandwidth_hz"):
            is_auto = (
                value is None
                or (isinstance(value, str) and value.strip().lower() in ("", "auto", "0"))
                or (
                    isinstance(value, (int, float))
                    and not isinstance(value, bool)
                    and value == 0
                )
            )
            if is_auto:
                parsed: int | None = None
            else:
                try:
                    text = value.strip().replace(",", ".") if isinstance(value, str) else value
                    raw = float(text)
                except (TypeError, ValueError):
                    return False
                if not math.isfinite(raw) or raw < B200_FILTER_MIN or raw > B200_FILTER_MAX:
                    return False
                parsed = min(B200_FILTER_CHOICES, key=lambda hz: abs(hz - raw))
            previous = self._baseband_filter_hz
            if parsed == previous:
                return True
            self._baseband_filter_hz = parsed
            if self._opened:
                try:
                    await asyncio.to_thread(self._set_bandwidth_sync, parsed)
                except Exception as exc:  # noqa: BLE001
                    self._baseband_filter_hz = previous
                    log.warning("B200 bandwidth apply failed: %s", exc)
                    return False
            self._reset_spectrum_filters()
            return True
        if key in ("wire_format", "otw_format", "usb_format"):
            wire = str(value or "").strip().lower()
            if wire not in B200_WIRE_FORMATS:
                return False
            if wire == self._wire_format:
                return True
            previous = self._wire_format
            self._wire_format = wire
            if not await self._reopen_with_options():
                self._wire_format = previous
                if self._opened:
                    await self._reopen_with_options()
                return False
            return True
        if key == "num_recv_frames":
            if value is None or (isinstance(value, str) and value.strip().lower() in ("", "auto", "0")):
                # "Auto" means the B200 safe default (256 x 16 KiB), not UHD's
                # tiny 16 x 8176 defaults which overflow above ~20 MS/s.
                parsed_frames = B200_DEFAULT_NUM_RECV_FRAMES
            else:
                try:
                    parsed_frames = int(round(float(value)))
                except (TypeError, ValueError):
                    return False
                if not 1 <= parsed_frames <= 4096:
                    return False
            if parsed_frames == self._num_recv_frames:
                return True
            previous = self._num_recv_frames
            self._num_recv_frames = parsed_frames
            if not await self._reopen_with_options():
                self._num_recv_frames = previous
                if self._opened:
                    await self._reopen_with_options()
                return False
            return True
        if key == "recv_frame_size":
            if value is None or (isinstance(value, str) and value.strip().lower() in ("", "auto", "0")):
                parsed_size = B200_DEFAULT_RECV_FRAME_SIZE
            else:
                try:
                    parsed_size = int(round(float(value)))
                except (TypeError, ValueError):
                    return False
                if not 512 <= parsed_size <= 32768:
                    return False
                if parsed_size > B200_WINDOWS_MAX_RECV_FRAME_SIZE:
                    return False
            if parsed_size == self._recv_frame_size:
                return True
            previous = self._recv_frame_size
            self._recv_frame_size = parsed_size
            if not await self._reopen_with_options():
                self._recv_frame_size = previous
                if self._opened:
                    await self._reopen_with_options()
                return False
            return True
        if key == "master_clock_rate":
            is_auto = (
                value is None
                or (isinstance(value, str) and value.strip().lower() in ("", "auto", "0"))
                or (
                    isinstance(value, (int, float))
                    and not isinstance(value, bool)
                    and value == 0
                )
            )
            if is_auto:
                parsed_clock: int | None = None
            else:
                try:
                    raw_clock = float(str(value).strip().replace(",", ".")) if isinstance(value, str) else float(value)
                except (TypeError, ValueError):
                    return False
                if not math.isfinite(raw_clock):
                    return False
                parsed_clock = int(round(raw_clock))
                if not (B200_MASTER_CLOCK_MIN <= parsed_clock <= B200_MASTER_CLOCK_MAX):
                    return False
            if parsed_clock == self._master_clock_rate:
                return True
            previous_clock = self._master_clock_rate
            self._master_clock_rate = parsed_clock
            if not await self._reopen_with_options():
                self._master_clock_rate = previous_clock
                if self._opened:
                    await self._reopen_with_options()
                return False
            return True
        if key in ("clock_source", "time_source"):
            text = str(value or "").strip().lower()
            allowed = B200_CLOCK_SOURCES if key == "clock_source" else B200_TIME_SOURCES
            if text not in allowed:
                return False
            previous_source = self._clock_source if key == "clock_source" else self._time_source
            if text == previous_source:
                return True
            if key == "clock_source":
                self._clock_source = text
            else:
                self._time_source = text
            if not await self._reopen_with_options():
                if key == "clock_source":
                    self._clock_source = previous_source
                else:
                    self._time_source = previous_source
                if self._opened:
                    await self._reopen_with_options()
                return False
            return True
        return False

    # -- stream state notifications -------------------------------------
    def _notify_stream(self) -> None:
        ev, loop = self._stream_event, self._stream_loop
        if ev is not None and loop is not None:
            with contextlib.suppress(RuntimeError):
                loop.call_soon_threadsafe(ev.set)

    def _set_stream_failure(self, message: str) -> None:
        if not self._stream_fail:
            self._stream_fail = message
        self._notify_stream()

    # -- bridge process / sockets ---------------------------------------
    @staticmethod
    def _recv_exact(sock: socket.socket, count: int) -> bytes:
        chunks: list[bytes] = []
        got = 0
        while got < count:
            part = sock.recv(count - got)
            if not part:
                raise ConnectionError("UHD bridge closed the data stream")
            chunks.append(part)
            got += len(part)
        return b"".join(chunks)

    @staticmethod
    def _recv_line(sock: socket.socket, timeout: float) -> str:
        sock.settimeout(timeout)
        buf = bytearray()
        while len(buf) < 65536:
            byte = sock.recv(1)
            if not byte:
                raise ConnectionError("UHD bridge closed the control channel")
            if byte == b"\n":
                break
            buf.extend(byte)
        return buf.decode("utf-8", "replace").strip()

    def _drain_stderr(self, stream) -> None:
        try:
            for raw in iter(stream.readline, b""):
                line = raw.decode("utf-8", "replace").strip()
                if not line:
                    continue
                # UHD prints one 'O' per overflow on a single line.  Collapse
                # long bursts so they do not flood the server log.
                stripped = line.lstrip()
                if stripped.startswith("O") and len(stripped) > 64:
                    marks = len(stripped) - len(stripped.lstrip("O"))
                    if marks >= 32:
                        tail = stripped[marks:].strip()
                        line = f"[UHD] overflow burst: O x{marks}" + (
                            f" {tail}" if tail else ""
                        )
                self._stderr_lines.append(line)
                low = line.lower()
                if any(word in low for word in ("error", "fail", "exception", "no device", "overflow")):
                    log.warning("UHD: %s", line)
                elif "raw_io" in low:
                    log.info("UHD: %s", line)
                else:
                    log.debug("UHD: %s", line)
        except Exception:  # noqa: BLE001
            pass

    def _reader_loop(self, sock: socket.socket) -> None:
        try:
            while not self._closing:
                header = self._recv_exact(sock, _FRAME_HEADER.size)
                magic, samples, flags, _seq = _FRAME_HEADER.unpack(header)
                if magic != _FRAME_MAGIC:
                    raise ConnectionError("UHD bridge sent an invalid frame")
                payload = self._recv_exact(sock, samples * 4) if samples else b""
                if flags & _FRAME_FLAG_FATAL:
                    self._set_stream_failure("UHD stream error")
                    return
                if flags & _FRAME_FLAG_OVERFLOW:
                    with self._rx_lock:
                        self._overflow_count += 1
                        overflow_total = self._overflow_count
                    now = time.monotonic()
                    if now - self._last_overflow_log >= 2.0:
                        self._last_overflow_log = now
                        log.warning(
                            "B200 UHD overflow (%d total); host/USB backpressure",
                            overflow_total,
                        )
                if not payload:
                    continue
                dropped_now = 0
                with self._rx_lock:
                    self._rx_frames.append((payload, flags))
                    self._rx_bytes += len(payload)
                    while self._rx_bytes > _RX_QUEUE_LIMIT and self._rx_frames:
                        dropped, _ = self._rx_frames.popleft()
                        self._rx_bytes -= len(dropped)
                        self._rx_dropped += 1
                        dropped_now += 1
                    dropped_total = self._rx_dropped
                if dropped_now:
                    now = time.monotonic()
                    if now - self._last_drop_log >= 2.0:
                        self._last_drop_log = now
                        log.warning(
                            "B200 host backlog drop (%d frame(s) total); lowering Fs or spectrum FPS helps",
                            dropped_total,
                        )
                self._notify_stream()
        except Exception as exc:  # noqa: BLE001
            if not self._closing:
                self._set_stream_failure(f"UHD stream failed: {exc}")

    def _bridge_error_text(self) -> str:
        lines = [line for line in self._stderr_lines if line.strip()]
        return lines[-1] if lines else ""

    def _ctrl_request(self, line: str, timeout: float = 3.0) -> str:
        sock = self._ctrl_sock
        if sock is None:
            raise ConnectionError("UHD bridge control channel is closed")
        with self._ctrl_lock:
            sock.sendall((line + "\n").encode("utf-8"))
            reply = self._recv_line(sock, timeout)
        if reply.startswith("OK"):
            return reply[2:].strip()
        if reply.startswith("ERR"):
            raise RuntimeError(f"UHD bridge: {reply[3:].strip() or 'error'}")
        raise RuntimeError(f"UHD bridge returned unexpected reply: {reply[:120]}")

    def _close_transport_sync(self) -> None:
        ctrl, data, proc = self._ctrl_sock, self._data_sock, self._proc
        if ctrl is not None:
            with contextlib.suppress(Exception):
                ctrl.sendall(b"QUIT\n")
        self._ctrl_sock = None
        self._data_sock = None
        self._proc = None
        for sock in (data, ctrl):
            if sock is not None:
                with contextlib.suppress(Exception):
                    sock.close()
        if proc is not None:
            try:
                proc.wait(timeout=2.0)
            except Exception:  # noqa: BLE001
                with contextlib.suppress(Exception):
                    proc.terminate()
                try:
                    proc.wait(timeout=2.0)
                except Exception:  # noqa: BLE001
                    with contextlib.suppress(Exception):
                        proc.kill()
                    with contextlib.suppress(Exception):
                        proc.wait(timeout=1.0)
            for stream in (proc.stdout, proc.stderr):
                if stream is not None:
                    with contextlib.suppress(Exception):
                        stream.close()
        self._reader = None
        self._stderr_thread = None

    def _open_sync(self) -> None:
        bridge_cmd = list(self._bridge_cmd) if self._bridge_cmd else []
        if not bridge_cmd:
            bridge = find_uhd_bridge()
            if bridge is None:
                raise RuntimeError(
                    "USRP B200mini requires UHD and sdrscan-uhd-bridge next to the server"
                )
            bridge_cmd = [str(bridge)]
        cmd = bridge_cmd + [
            "--rate", str(self.sample_rate),
            "--freq", str(int(self._freq or 100_000_000)),
            "--gain", f"{self._gain_db:.3f}",
        ]
        if self._serial:
            cmd += ["--serial", self._serial]
        if self._antenna:
            cmd += ["--antenna", self._antenna]
        if self._baseband_filter_hz is not None:
            cmd += ["--bandwidth", str(int(self._baseband_filter_hz))]
        effective_args = self._effective_uhd_args()
        if effective_args:
            cmd += ["--args", effective_args]

        kwargs: dict = {
            "stdin": subprocess.DEVNULL,
            "stdout": subprocess.PIPE,
            "stderr": subprocess.PIPE,
            "env": _bridge_env(cmd),
        }
        if os.name == "nt" and hasattr(subprocess, "CREATE_NO_WINDOW"):
            kwargs["creationflags"] = subprocess.CREATE_NO_WINDOW
        try:
            proc = subprocess.Popen(cmd, **kwargs)
        except OSError as exc:
            raise RuntimeError(f"cannot start UHD bridge: {exc}") from exc
        self._proc = proc
        self._stderr_lines.clear()
        self._rx_dropped = 0
        self._last_drop_log = 0.0
        self._stderr_thread = threading.Thread(
            target=self._drain_stderr, args=(proc.stderr,), daemon=True
        )
        self._stderr_thread.start()
        try:
            ready = _readline_with_timeout(proc.stdout, 25.0).decode("utf-8", "replace").strip()
            parts = ready.split()
            if len(parts) < 3 or parts[0] != "READY":
                raise RuntimeError(
                    f"UHD bridge failed to start: {ready or self._bridge_error_text() or 'no output'}"
                )
            ctrl_port, data_port = int(parts[1]), int(parts[2])
            ctrl = socket.create_connection(("127.0.0.1", ctrl_port), timeout=10.0)
            try:
                data = socket.create_connection(("127.0.0.1", data_port), timeout=10.0)
            except Exception:
                ctrl.close()
                raise
            self._ctrl_sock = ctrl
            self._data_sock = data
            with contextlib.suppress(OSError):
                data.setsockopt(socket.IPPROTO_TCP, socket.TCP_NODELAY, 1)
            with contextlib.suppress(OSError):
                data.setsockopt(socket.SOL_SOCKET, socket.SO_RCVBUF, 16 * 1024 * 1024)
            hello = self._recv_line(ctrl, 10.0)
            if not hello.startswith("OK"):
                raise RuntimeError(f"UHD bridge rejected the device: {hello}")
            state = _parse_state(hello[2:])
            if "rate" in state:
                self._apply_rate_metadata(int(round(float(state["rate"]))))
            if "freq" in state:
                self._freq = int(round(float(state["freq"])))
            if "gain" in state:
                with contextlib.suppress(ValueError):
                    self._gain_db = float(state["gain"])
                    self.info.gain_db = round(self._gain_db, 1)
            if state.get("antenna"):
                self._antenna = state["antenna"]
            serial = state.get("serial", "").strip()
            if serial:
                self._serial = serial
            product = state.get("product", "").strip()
            if product:
                self.info.name = product if product.upper().startswith("USRP") else f"USRP {product}"
                self.info.tuner = product
            self._reader = threading.Thread(
                target=self._reader_loop, args=(data,), daemon=True
            )
            self._reader.start()
            self._opened = True
            self.info.connected = True
            log.info(
                "connected to UHD USRP: %s (serial %s, %.3f MS/s, %.1f dB, antenna %s)",
                self.info.name, self._serial or "?", self.sample_rate / 1e6,
                self._gain_db, self._antenna or "default",
            )
        except BaseException:
            self._close_transport_sync()
            self._opened = False
            self.info.connected = False
            raise

    def _close_sync(self) -> None:
        self._closing = True
        self._close_transport_sync()
        self._opened = False
        with self._rx_lock:
            self._rx_frames.clear()
            self._rx_bytes = 0
        self._closing = False

    # -- lifecycle ------------------------------------------------------
    async def open(self) -> None:
        if self._opened and self._proc is not None:
            return
        self._closing = False
        self._stream_fail = None
        self._stream_loop = asyncio.get_running_loop()
        self._stream_event = asyncio.Event()
        self._reset_iq_state()
        self._filter_cache.clear()
        try:
            await asyncio.to_thread(self._open_sync)
        except BaseException:
            # Includes asyncio.CancelledError from an outer wait_for timeout:
            # kill the bridge so the next retry does not race it for the B200.
            await asyncio.to_thread(self._close_sync)
            self.info.connected = False
            self._stream_event = None
            self._stream_loop = None
            raise

    async def close(self) -> None:
        if self._closing and self._proc is None:
            return
        self._closing = True
        self.info.connected = False
        self._opened = False
        await asyncio.to_thread(self._close_sync)
        self._stream_event = None
        self._stream_loop = None
        self._closing = False
        self._freq = 0
        self._offset_hz = 0.0
        self._mix_phase = 0.0
        self._reset_iq_state()
        self._reset_spectrum_filters()

    # -- tuning / controls ----------------------------------------------
    def _tune_sync(self, freq: int) -> int:
        reply = self._ctrl_request(f"TUNE {int(freq)}")
        with contextlib.suppress(ValueError):
            return int(round(float(reply.split()[0])))
        return int(freq)

    def _set_gain_sync(self, db: float) -> float:
        reply = self._ctrl_request(f"GAIN {float(db):.3f}")
        with contextlib.suppress(ValueError):
            return float(reply.split()[0])
        return float(db)

    def _set_rate_sync(self, hz: int) -> int:
        reply = self._ctrl_request(f"RATE {int(hz)}")
        with contextlib.suppress(ValueError):
            return int(round(float(reply.split()[0])))
        return int(hz)

    def _set_antenna_sync(self, antenna: str) -> str:
        reply = self._ctrl_request(f"ANTENNA {antenna}")
        return reply.split()[0] if reply else antenna

    def _set_bandwidth_sync(self, hz: int | None) -> float:
        command = "BANDWIDTH auto" if hz is None else f"BANDWIDTH {int(hz)}"
        reply = self._ctrl_request(command)
        with contextlib.suppress(ValueError):
            return float(reply.split()[0])
        return float(hz or 0)

    async def tune(self, freq: int, mode: str) -> None:
        if mode != self._mode:
            self._deemph = 0.0
            self._base_tail = np.zeros(0, dtype=np.float32)
            self._mode = mode
        changed = int(freq) != int(self._freq) or not self._freq
        if not changed and self._offset_hz == 0.0:
            return
        new_freq = int(freq)
        self._freq = new_freq
        self._offset_hz = 0.0
        self._reset_iq_state()
        if changed:
            self._reset_spectrum_filters()
            if self._opened:
                actual = await asyncio.to_thread(self._tune_sync, new_freq)
                self._freq = actual

    async def set_gain(self, db: float | None) -> bool:
        if db is None:
            self._gain_db = B200_DEFAULT_GAIN
        else:
            try:
                value = float(db)
            except (TypeError, ValueError):
                return False
            if not math.isfinite(value):
                return False
            self._gain_db = max(B200_MIN_GAIN, min(B200_MAX_GAIN, value))
        self.info.gain_db = round(self._gain_db, 1)
        if self._opened:
            try:
                actual = await asyncio.to_thread(self._set_gain_sync, self._gain_db)
            except Exception as exc:  # noqa: BLE001
                log.warning("B200 gain apply failed: %s", exc)
                return False
            self._gain_db = actual
            self.info.gain_db = round(actual, 1)
        self._reset_spectrum_filters()
        return True

    async def set_sample_rate(self, hz: int) -> bool:
        try:
            requested = int(hz)
        except (TypeError, ValueError):
            return False
        target = self.normalize_sample_rate(requested)
        if requested != target:
            return False
        if target == self.sample_rate and self.info.sample_rate == target:
            return True
        if not self._opened:
            self._apply_rate_metadata(target)
            self._reset_iq_state()
            self._filter_cache.clear()
            return True
        try:
            actual = await asyncio.to_thread(self._set_rate_sync, target)
        except Exception as exc:  # noqa: BLE001
            log.warning("B200 set rate %s failed: %s", target, exc)
            return False
        self._apply_rate_metadata(actual)
        self._reset_iq_state()
        self._reset_spectrum_filters()
        self._filter_cache.clear()
        return True

    # -- streaming -------------------------------------------------------
    async def _take_frame(self) -> tuple[bytes, int]:
        while True:
            if self._stream_fail:
                raise ConnectionError(self._stream_fail)
            if not self._opened:
                raise ConnectionError("B200 device is not open")
            ev = self._stream_event
            frame: tuple[bytes, int] | None = None
            with self._rx_lock:
                if self._rx_frames:
                    frame = self._rx_frames.popleft()
                    self._rx_bytes -= len(frame[0])
            if frame is not None:
                await asyncio.sleep(0)
                return frame
            if ev is None:
                raise ConnectionError("B200 stream unavailable")
            ev.clear()
            try:
                await asyncio.wait_for(ev.wait(), timeout=1.5)
            except asyncio.TimeoutError as exc:
                if self._stream_fail:
                    raise ConnectionError(self._stream_fail) from exc
                raise ConnectionError("B200 stream timeout") from exc

    def _log_overflow(self, flags: int) -> None:
        if not (flags & _FRAME_FLAG_OVERFLOW):
            return
        now = time.monotonic()
        if now - self._last_overflow_log < 2.0:
            return
        self._last_overflow_log = now
        with self._rx_lock:
            count = self._overflow_count
        log.warning("B200 UHD overflow (%d total); host/USB backpressure", count)

    async def read(self):
        if not self._opened:
            raise RuntimeError("B200 device is not open")
        # The bridge sends short (~2 ms) chunks so UHD's RAW_IO receive ring
        # never waits on a large localhost send.  Reassemble one 16 ms DSP
        # frame here without a Python per-sample loop.
        target = max(1, int(self._chunk_bytes))
        raw = None
        flags = 0
        if not self._raw_buf and not self._raw_flags:
            payload, chunk_flags = await self._take_frame()
            if len(payload) == target:
                raw = payload
                flags = chunk_flags
            else:
                self._raw_buf.extend(payload)
                self._raw_flags |= chunk_flags
        if raw is None:
            while len(self._raw_buf) < target:
                payload, chunk_flags = await self._take_frame()
                self._raw_buf.extend(payload)
                self._raw_flags |= chunk_flags
            flags = self._raw_flags
            self._raw_flags = 0
            if len(self._raw_buf) == target:
                raw = self._raw_buf
                self._raw_buf = bytearray()
            else:
                raw = bytes(self._raw_buf[:target])
                del self._raw_buf[:target]
        self._log_overflow(flags)

        def _process():
            arr = np.frombuffer(raw, dtype="<i2")
            count = (arr.size // 2) * 2
            if count <= 0:
                return None
            # Interleaved int16 -> float32 complex64.  The native kernel also
            # removes the zero-IF LO DC offset (fused); NumPy is the fallback.
            lib = _fast_dsp()
            cu8 = None
            if self.want_iq_cu8:
                f = np.multiply(arr[:count], np.float32(1.0 / _ADC_SCALE), dtype=np.float32)
                iq = f.view(np.complex64)
                if lib is not None and hasattr(lib, "sdr_dc_block_cf32"):
                    lib.sdr_dc_block_cf32(
                        iq.ctypes.data_as(ctypes.c_void_p), count // 2)
                else:
                    iq -= iq.mean()
                # Record the same DC-free IQ the live spectrum/demodulator uses,
                # otherwise the saved cu8 gets a centre LO spike absent from the
                # panorama (recorded signal differs from what is seen).
                flat = iq.reshape(-1).view(np.float32) if iq.flags.c_contiguous else iq.view(np.float32)
                # Round (not truncate) to keep a zero-mean cu8 file: truncation
                # biases it by -0.5 LSB and shows up as a +25 dB centre spike.
                cu8 = np.rint(np.clip(
                    flat * np.float32(127.5) + np.float32(127.5), 0.0, 255.0
                )).astype(np.uint8).tobytes()
            else:
                iq = np.empty(count // 2, dtype=np.complex64)
                if lib is not None and hasattr(lib, "sdr_i16_to_cf32_dc"):
                    lib.sdr_i16_to_cf32_dc(
                        arr.ctypes.data_as(ctypes.c_void_p),
                        count,
                        ctypes.c_float(1.0 / _ADC_SCALE),
                        iq.ctypes.data_as(ctypes.c_void_p),
                    )
                else:
                    f = np.multiply(arr[:count], np.float32(1.0 / _ADC_SCALE), dtype=np.float32)
                    iq = f.view(np.complex64)
                    iq -= iq.mean()
            raw_iq = iq.copy() if self._wideband_iq else None
            chunk = self._demod_iq(iq)
            if raw_iq is not None:
                chunk.raw_iq = raw_iq
                chunk.raw_iq_scale = 1.0
            if cu8 is not None:
                chunk.iq_cu8 = cu8
            return chunk

        chunk = await run_dsp_thread(_process)
        if chunk is None:
            raise ConnectionError("B200 stream empty")
        return chunk

    async def skip(self) -> None:
        with self._rx_lock:
            self._rx_frames.clear()
            self._rx_bytes = 0
        self._raw_buf.clear()
        self._raw_flags = 0
        await asyncio.sleep(0.02)

    async def drain(self, quiet: float = 0.02, budget: float = 0.08) -> int:
        discarded = 0
        end = time.monotonic() + max(0.02, min(0.08, float(budget)))
        while time.monotonic() < end:
            await asyncio.sleep(0.008)
            with self._rx_lock:
                for frame, _flags in self._rx_frames:
                    discarded += len(frame)
                self._rx_frames.clear()
                self._rx_bytes = 0
            self._raw_buf.clear()
            self._raw_flags = 0
        return discarded
