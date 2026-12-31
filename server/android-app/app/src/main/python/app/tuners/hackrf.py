# SPDX-License-Identifier: GPL-3.0-or-later
"""HackRF One SDR backend through libhackrf (ctypes + libusb).

The receiver streams interleaved signed 8-bit I/Q samples from libhackrf's
asynchronous RX callback into the same numpy DSP pipeline as RTL-SDR/SDRplay/
Fobos.  Supports HackRF One (USB ``1d50:6089``) and Jawbreaker/rad1o; on
Windows the server bundles ``libhackrf.dll``, on Linux the system
``libhackrf.so.0`` is used, and the Android APK bundles ``libhackrfusb.so``
(libusb built with the private ``HACKRF_USB_FD`` env passed by Kotlin).
"""
from __future__ import annotations

import asyncio
import contextlib
import ctypes as C
import ctypes.util
import logging
import math
import os
import sys
import threading
import time
from collections import deque
from pathlib import Path

import numpy as np

from .. import config
from ..models import SdrInfo
from .base import parse_option_bool, run_dsp_thread
from .rtltcp import RtltcpDevice

log = logging.getLogger(__name__)

HACKRF_VID = 0x1D50
HACKRF_PID_ONE = 0x6089
HACKRF_PID_JAWBREAKER = 0x604B
HACKRF_PID_RAD1O = 0xCC15
HACKRF_USB_IDS = (HACKRF_PID_ONE, HACKRF_PID_JAWBREAKER, HACKRF_PID_RAD1O)

_MIN_RATE = 2_000_000
_MAX_RATE = 20_000_000
_MIN_FREQ = 1_000_000
_MAX_FREQ = 6_000_000_000
_ADC_SCALE = 128.0
_CHUNK_SECONDS = 0.016           # ~16 ms DSP blocks
_BASEBAND_FILTER_CHOICES = (
    1_750_000, 2_500_000, 3_500_000, 5_000_000,
    5_500_000, 6_000_000, 7_000_000, 8_000_000,
    9_000_000, 10_000_000, 12_000_000, 14_000_000,
    15_000_000, 20_000_000, 24_000_000, 28_000_000,
)
_SPECTRUM_EVERY = 1              # candidates each chunk; wall-time gate below
_SPECTRUM_MIN_INTERVAL = 0.056   # ~64 ms waterfall rows (~15.6 fps)
_CALLBACK_BYTES = 262_144        # libhackrf TRANSFER_BUFFER_SIZE
_RX_QUEUE_LIMIT = 8 * 1024 * 1024  # protect against runaway backlog

_LOCK = threading.Lock()
_LIB = None
_LIB_PATH = ""
_INITIALIZED = False
_CALLBACK_TYPE = None


class _DeviceList(C.Structure):
    _fields_ = [
        ("serial_numbers", C.POINTER(C.c_char_p)),
        ("usb_board_ids", C.POINTER(C.c_int)),
        ("usb_device_index", C.POINTER(C.c_int)),
        ("devicecount", C.c_int),
        ("usb_devices", C.POINTER(C.c_void_p)),
        ("usb_devicecount", C.c_int),
    ]


class _Transfer(C.Structure):
    _fields_ = [
        ("device", C.c_void_p),
        ("buffer", C.POINTER(C.c_uint8)),
        ("buffer_length", C.c_int),
        ("valid_length", C.c_int),
        ("rx_ctx", C.c_void_p),
        ("tx_ctx", C.c_void_p),
    ]


def _libhackrf_candidates() -> list[str]:
    out: list[str] = []
    env = str(os.environ.get("SDRSCAN_HACKRF_LIB", "") or "").strip()
    if env:
        out.append(env)
    if os.name == "nt":
        names = ("libhackrf.dll", "hackrf.dll")
        roots: list[Path] = []
        with contextlib.suppress(Exception):
            roots.append(Path(sys.executable).resolve().parent)
            if getattr(sys, "frozen", False):
                roots.append(Path(getattr(sys, "_MEIPASS", "")))
        with contextlib.suppress(Exception):
            roots.append(Path(config.PROJECT_DIR))
            roots.append(Path(config.SERVER_DIR))
            roots.append(Path(config.CORE_DIR))
            exe = str(getattr(config, "RTL_TCP_EXE", "") or "").strip()
            if exe:
                roots.append(Path(exe).expanduser().resolve().parent)
        subs = [
            Path("."),
            Path("vendor") / "windows-hackrf",
            Path("windows-hackrf"),
            Path("vendor") / "windows-rtlsdr",
            Path("vendor"),
        ]
        seen: set[str] = set()
        for root in roots:
            for sub in subs:
                for name in names:
                    candidate = root / sub / name
                    key = str(candidate).lower()
                    if key not in seen:
                        seen.add(key)
                        out.append(str(candidate))
        out += ["libhackrf.dll", "hackrf.dll"]
    else:
        with contextlib.suppress(Exception):
            found = ctypes.util.find_library("hackrf")
            if found:
                out.append(found)
        out += [
            "libhackrfusb.so",
            "libhackrf.so.0",
            "libhackrf.so",
            "/usr/lib/x86_64-linux-gnu/libhackrf.so.0",
            "/usr/lib/aarch64-linux-gnu/libhackrf.so.0",
            "/usr/lib/libhackrf.so.0",
            "/usr/local/lib/libhackrf.so.0",
        ]
    return out


def _bind_lib(lib) -> None:
    lib.hackrf_init.argtypes = []
    lib.hackrf_init.restype = C.c_int
    lib.hackrf_device_list.argtypes = []
    lib.hackrf_device_list.restype = C.POINTER(_DeviceList)
    lib.hackrf_device_list_open.argtypes = [
        C.POINTER(_DeviceList), C.c_int, C.POINTER(C.c_void_p)
    ]
    lib.hackrf_device_list_open.restype = C.c_int
    lib.hackrf_device_list_free.argtypes = [C.POINTER(_DeviceList)]
    lib.hackrf_device_list_free.restype = None
    lib.hackrf_open_by_serial.argtypes = [C.c_char_p, C.POINTER(C.c_void_p)]
    lib.hackrf_open_by_serial.restype = C.c_int
    lib.hackrf_close.argtypes = [C.c_void_p]
    lib.hackrf_close.restype = C.c_int
    lib.hackrf_set_freq.argtypes = [C.c_void_p, C.c_uint64]
    lib.hackrf_set_freq.restype = C.c_int
    lib.hackrf_set_sample_rate.argtypes = [C.c_void_p, C.c_double]
    lib.hackrf_set_sample_rate.restype = C.c_int
    lib.hackrf_set_baseband_filter_bandwidth.argtypes = [C.c_void_p, C.c_uint32]
    lib.hackrf_set_baseband_filter_bandwidth.restype = C.c_int
    lib.hackrf_set_amp_enable.argtypes = [C.c_void_p, C.c_uint8]
    lib.hackrf_set_amp_enable.restype = C.c_int
    lib.hackrf_set_lna_gain.argtypes = [C.c_void_p, C.c_uint32]
    lib.hackrf_set_lna_gain.restype = C.c_int
    lib.hackrf_set_vga_gain.argtypes = [C.c_void_p, C.c_uint32]
    lib.hackrf_set_vga_gain.restype = C.c_int
    lib.hackrf_set_antenna_enable.argtypes = [C.c_void_p, C.c_uint8]
    lib.hackrf_set_antenna_enable.restype = C.c_int
    lib.hackrf_board_id_read.argtypes = [C.c_void_p, C.POINTER(C.c_uint8)]
    lib.hackrf_board_id_read.restype = C.c_int
    lib.hackrf_version_string_read.argtypes = [C.c_void_p, C.c_char_p, C.c_uint8]
    lib.hackrf_version_string_read.restype = C.c_int
    lib.hackrf_error_name.argtypes = [C.c_int]
    lib.hackrf_error_name.restype = C.c_char_p
    lib.hackrf_board_id_name.argtypes = [C.c_int]
    lib.hackrf_board_id_name.restype = C.c_char_p
    if hasattr(lib, "hackrf_stop_rx"):
        lib.hackrf_stop_rx.argtypes = [C.c_void_p]
        lib.hackrf_stop_rx.restype = C.c_int
    if hasattr(lib, "hackrf_is_streaming"):
        lib.hackrf_is_streaming.argtypes = [C.c_void_p]
        lib.hackrf_is_streaming.restype = C.c_int
    if hasattr(lib, "hackrf_get_transfer_buffer_size"):
        lib.hackrf_get_transfer_buffer_size.argtypes = []
        lib.hackrf_get_transfer_buffer_size.restype = C.c_uint32


def _load_lib():
    global _LIB, _LIB_PATH, _INITIALIZED, _CALLBACK_TYPE
    with _LOCK:
        if _LIB is not None:
            return _LIB, _LIB_PATH
        last_exc: Exception | None = None
        for candidate in _libhackrf_candidates():
            if not candidate:
                continue
            p = Path(candidate)
            if p.is_absolute() and not p.is_file():
                continue
            try:
                if os.name == "nt":
                    with contextlib.suppress(Exception):
                        os.add_dll_directory(str(p.resolve().parent))
                    lib = C.WinDLL(str(p)) if p.is_absolute() else C.WinDLL(candidate)
                else:
                    lib = C.CDLL(candidate)
                _bind_lib(lib)
                _CALLBACK_TYPE = C.CFUNCTYPE(C.c_int, C.POINTER(_Transfer))
                lib.hackrf_start_rx.argtypes = [C.c_void_p, _CALLBACK_TYPE, C.c_void_p]
                lib.hackrf_start_rx.restype = C.c_int
                rc = int(lib.hackrf_init())
                if rc != 0:
                    raise RuntimeError(f"hackrf_init failed: {_error_text(lib, rc)}")
                _LIB = lib
                _LIB_PATH = str(p if p.is_absolute() else Path(candidate).resolve())
                _INITIALIZED = True
                return _LIB, _LIB_PATH
            except Exception as exc:  # noqa: BLE001
                last_exc = exc
                continue
        raise RuntimeError(
            "libhackrf not found (install libhackrf0/libhackrf or bundle libhackrf.dll); "
            f"last error: {last_exc}"
        )


def _error_text(lib, rc: int) -> str:
    try:
        if lib is not None:
            raw = lib.hackrf_error_name(int(rc))
            if raw:
                return f"{raw.decode('ascii', 'replace')} ({rc})"
    except Exception:  # noqa: BLE001
        pass
    return f"hackrf error {rc}"


def _device_list_items(lib) -> list[dict]:
    dl = lib.hackrf_device_list()
    if not dl:
        return []
    out: list[dict] = []
    try:
        d = dl.contents
        for i in range(max(0, int(d.devicecount))):
            serial = ""
            if d.serial_numbers:
                raw = d.serial_numbers[i]
                if raw:
                    serial = raw.decode("utf-8", "replace").strip()
            board_id = 0
            if d.usb_board_ids:
                board_id = int(d.usb_board_ids[i])
            out.append({"index": i, "serial": serial, "board_id": board_id})
    finally:
        with contextlib.suppress(Exception):
            lib.hackrf_device_list_free(dl)
    return out


def list_hackrf_devices() -> list[dict]:
    """Connected HackRF receivers (empty if libhackrf is unavailable)."""
    try:
        lib, _ = _load_lib()
        return _device_list_items(lib)
    except Exception as exc:  # noqa: BLE001 - discovery must never break startup
        log.debug("HackRF enumeration failed: %s", exc)
        return []


def _board_name(lib, board_id: int) -> str:
    try:
        raw = lib.hackrf_board_id_name(int(board_id))
        if raw:
            name = raw.decode("ascii", "replace").strip()
            if name:
                return name
    except Exception:  # noqa: BLE001
        pass
    return "HackRF One"


class HackrfDevice(RtltcpDevice):
    """HackRF One receiver via libhackrf (interleaved int8 I/Q)."""

    def __init__(
        self,
        dev_id: str = "hackrf0",
        sample_rate: int = 8_000_000,
        gain: float | None = None,
        serial: str = "",
    ) -> None:
        rate = max(_MIN_RATE, min(_MAX_RATE, int(sample_rate or 8_000_000)))
        super().__init__("hackrf", 0, dev_id=dev_id, sample_rate=rate, gain=None)
        self.info = SdrInfo(
            id=dev_id,
            name="HackRF One",
            driver="hackrf",
            min_freq=_MIN_FREQ,
            max_freq=_MAX_FREQ,
            sample_rate=rate,
            tuner="HackRF One",
            max_sample_rate=_MAX_RATE,
            gain_db=round(float(gain), 1) if gain is not None else None,
        )
        self._serial = str(serial or "").strip()
        self._gain_db = float(gain) if gain is not None else None
        # Explicit hardware stages.  The combined RF-gain slider maps into
        # these values; the Devices tab can also set LNA / VGA / AMP directly.
        self._lna_db, self._vga_db, _amp = self._gain_values(self._gain_db)
        self._amp = bool(_amp)
        self._bias_tee = False
        self._baseband_filter_hz: int | None = None
        self._lib = None
        self._handle = None
        self._callback = None
        self._streaming = False
        self._closing = False
        self._stream_fail: str | None = None
        self._stream_event: asyncio.Event | None = None
        self._stream_loop: asyncio.AbstractEventLoop | None = None
        self._rx_lock = threading.Lock()
        self._rx_chunks: deque[bytes] = deque()
        self._rx_bytes = 0
        self._ctrl_lock = threading.Lock()
        self._io_lock = threading.Lock()
        self._read_lock: asyncio.Lock | None = None
        self._opened = False
        self._input_iq_scale = 1.0
        self._spectrum_power_scale = 1.0
        self._spectrum_remove_segment_dc = True
        self._spectrum_emit_every = _SPECTRUM_EVERY
        self._spectrum_auto_min_interval = _SPECTRUM_MIN_INTERVAL
        self._spectrum_min_interval = _SPECTRUM_MIN_INTERVAL
        self._spectrum_chunk_index = 0
        self.want_iq_cu8 = False
        self._wideband_iq = False
        self._apply_rate_metadata(rate)

    # -- geometry / rate helpers ----------------------------------------
    def normalize_sample_rate(self, hz: int) -> int:
        try:
            value = int(round(float(hz)))
        except (TypeError, ValueError):
            value = self.sample_rate or 8_000_000
        return max(_MIN_RATE, min(_MAX_RATE, value))

    def rate_for_bounds(self, hz: int) -> int:
        return self.normalize_sample_rate(hz)

    def _set_rate_sizes(self, rate: int) -> None:
        rate = max(_MIN_RATE, int(rate))
        samples = max(4096, int(round(rate * _CHUNK_SECONDS / 1024.0)) * 1024)
        self._chunk_samples = samples
        self._chunk_bytes = samples * 2
        self._block = self._chunk_bytes

    def _apply_rate_metadata(self, rate: int) -> None:
        rate = self.normalize_sample_rate(rate)
        self.sample_rate = int(rate)
        self.info.sample_rate = int(rate)
        self.info.max_sample_rate = _MAX_RATE
        self.max_sample_rate = _MAX_RATE
        self._set_rate_sizes(rate)

    def _reset_iq_state(self) -> None:
        self._iq_tail = np.zeros(0, dtype=np.complex64)
        self._decim_tail = np.zeros(0, dtype=np.complex64)
        self._base_tail = np.zeros(0, dtype=np.float32)
        self._audio_tail = np.zeros(0, dtype=np.float32)
        self._mix_phase = 0.0
        self._mix_rot = None
        self._mix_key = None
        self._mix_rot_age = 0
        self._spectrum_chunk_index = 0

    # -- gain mapping ----------------------------------------------------
    def _gain_values(self, db: float | None) -> tuple[int, int, int]:
        """Map UI 0..50 dB to (LNA dB 0..40/8, VGA dB 0..62/2, RF amp 0/1)."""
        if db is None:
            # No AGC on HackRF: a robust high-gain default (48 dB total).
            return 24, 24, 0
        target = max(0.0, min(50.0, float(db)))
        lna = min(40, int(target // 8) * 8)
        vga = int(round(max(0.0, target - lna) / 2.0)) * 2
        vga = max(0, min(62, vga))
        amp = 0
        return lna, vga, amp

    def _apply_hardware_options_sync(self, *, restore_auto_filter: bool = False) -> None:
        lib, handle = self._lib, self._handle
        if lib is None or not handle:
            return
        with self._ctrl_lock:
            rc = int(lib.hackrf_set_antenna_enable(handle, 1 if self._bias_tee else 0))
            if rc != 0:
                raise RuntimeError(f"HackRF bias-tee setup failed: {_error_text(lib, rc)}")
            if self._baseband_filter_hz is not None:
                rc = int(lib.hackrf_set_baseband_filter_bandwidth(
                    handle, int(self._baseband_filter_hz)
                ))
                if rc != 0:
                    raise RuntimeError(
                        f"HackRF baseband filter setup failed: {_error_text(lib, rc)}"
                    )
            elif restore_auto_filter:
                rc = int(lib.hackrf_set_sample_rate(handle, float(self.sample_rate)))
                if rc != 0:
                    raise RuntimeError(
                        f"HackRF auto filter restore failed: {_error_text(lib, rc)}"
                    )

    def hardware_options(self) -> dict:
        return {
            "bias_tee": bool(self._bias_tee),
            "bias_tee_supported": True,
            "baseband_filter_hz": self._baseband_filter_hz,
            "baseband_filter_supported": True,
            "baseband_filter_choices": list(_BASEBAND_FILTER_CHOICES),
        }

    async def set_hardware_option(self, key: str, value: object) -> bool:
        key = str(key or "").strip().lower()
        if key == "bias_tee":
            parsed = parse_option_bool(value)
            if parsed is None:
                return False
            self._bias_tee = parsed
            restore_auto = False
        elif key == "baseband_filter_hz":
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
                parsed_filter: int | None = None
            else:
                try:
                    text = value.strip().replace(",", ".") if isinstance(value, str) else value
                    raw = float(text)
                except (TypeError, ValueError):
                    return False
                if not math.isfinite(raw) or raw < 1_000_000 or raw > 30_000_000:
                    return False
                parsed_filter = min(_BASEBAND_FILTER_CHOICES, key=lambda hz: abs(hz - raw))
            self._baseband_filter_hz = parsed_filter
            restore_auto = parsed_filter is None
        else:
            return False
        if self._opened and self._handle:
            try:
                await asyncio.to_thread(
                    self._apply_hardware_options_sync,
                    restore_auto_filter=restore_auto,
                )
            except Exception as exc:  # noqa: BLE001
                log.warning("HackRF hardware option apply failed: %s", exc)
                return False
        self._reset_spectrum_filters()
        return True

    def _apply_gain_sync(self, db: float | None = None) -> None:
        lib, handle = self._lib, self._handle
        if lib is None or not handle:
            return
        lna, vga, amp = int(self._lna_db), int(self._vga_db), int(bool(self._amp))
        with self._ctrl_lock:
            for fn, arg in (
                (lib.hackrf_set_amp_enable, amp),
                (lib.hackrf_set_lna_gain, lna),
                (lib.hackrf_set_vga_gain, vga),
            ):
                rc = int(fn(handle, arg))
                if rc != 0:
                    raise RuntimeError(
                        f"HackRF gain setup failed: {_error_text(lib, rc)}"
                    )

    def gain_profile(self) -> dict:
        return {
            "lna_db": round(float(self._lna_db), 1),
            "vga_db": round(float(self._vga_db), 1),
            "amp": bool(self._amp),
            "lna_choices": [0.0, 8.0, 16.0, 24.0, 32.0, 40.0],
            "vga_min": 0.0,
            "vga_max": 62.0,
            "vga_step": 2.0,
            "vga_supported": True,
            "amp_supported": True,
        }

    async def set_gain_profile(
        self,
        lna_db: float | None = None,
        vga_db: float | None = None,
        amp: bool | None = None,
    ) -> bool:
        def parse(value: float, lo: float, hi: float, step: float) -> float | None:
            try:
                v = float(value)
            except (TypeError, ValueError):
                return None
            if not math.isfinite(v):
                return None
            v = max(lo, min(hi, v))
            steps = round((v - lo) / step)
            return max(lo, min(hi, lo + steps * step))

        if lna_db is not None:
            parsed = parse(lna_db, 0.0, 40.0, 8.0)
            if parsed is None:
                return False
            self._lna_db = int(parsed)
        if vga_db is not None:
            parsed = parse(vga_db, 0.0, 62.0, 2.0)
            if parsed is None:
                return False
            self._vga_db = int(parsed)
        if amp is not None:
            self._amp = bool(amp)
        self._gain_db = float(self._lna_db + self._vga_db)
        self.info.gain_db = round(self._gain_db, 1)
        if self._opened and self._handle:
            try:
                await asyncio.to_thread(self._apply_gain_sync, self._gain_db)
            except Exception as exc:  # noqa: BLE001
                log.warning("HackRF gain profile apply failed: %s", exc)
                return False
        self._reset_spectrum_filters()
        return True

    def set_iq_recording_enabled(self, enabled: bool) -> None:
        self.want_iq_cu8 = bool(enabled)

    def set_wideband_iq_enabled(self, enabled: bool) -> None:
        """Let the wideband scanner reuse this receiver's normalized IQ."""
        self._wideband_iq = bool(enabled)

    def set_spectrum_fps(self, fps) -> bool:
        """Waterfall frame-rate target (auto or stable presets)."""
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
        # Chunks are ~16 ms apart; aim slightly below the requested period so
        # the gate lands on the intended chunk boundary (15->64 ms,
        # 20->48 ms, 30->32 ms) instead of drifting to the next one.
        self._spectrum_min_interval = max(0.010, 1.0 / value - 0.006)
        return True

    # -- low-level conversion / callback ---------------------------------
    def _notify_stream(self) -> None:
        ev, loop = self._stream_event, self._stream_loop
        if ev is not None and loop is not None:
            with contextlib.suppress(RuntimeError):
                loop.call_soon_threadsafe(ev.set)

    def _set_stream_failure(self, message: str) -> None:
        self._stream_fail = message
        self._notify_stream()

    def _on_rx(self, tptr) -> int:
        if not tptr or self._closing:
            return 0
        try:
            tr = tptr.contents
            length = int(tr.valid_length)
            if length <= 0:
                return 0
            data = C.string_at(tr.buffer, length)
            with self._rx_lock:
                self._rx_chunks.append(data)
                self._rx_bytes += len(data)
                if self._rx_bytes > _RX_QUEUE_LIMIT:
                    # Drop the oldest queued block if DSP fell behind.
                    while self._rx_bytes > _RX_QUEUE_LIMIT and self._rx_chunks:
                        dropped = self._rx_chunks.popleft()
                        self._rx_bytes -= len(dropped)
        except Exception as exc:  # noqa: BLE001
            self._set_stream_failure(f"HackRF callback failed: {exc}")
        self._notify_stream()
        return 0

    def _start_rx_sync(self) -> None:
        lib, handle = self._lib, self._handle
        if lib is None or not handle:
            raise RuntimeError("HackRF device is not open")
        if self._callback is None:
            cb_type = _CALLBACK_TYPE or C.CFUNCTYPE(C.c_int, C.POINTER(_Transfer))
            self._callback = cb_type(self._on_rx)
        with self._ctrl_lock:
            rc = int(lib.hackrf_start_rx(handle, self._callback, None))
        if rc != 0:
            raise RuntimeError(f"HackRF start RX failed: {_error_text(lib, rc)}")
        self._streaming = True

    def _stop_rx_sync(self) -> None:
        lib, handle = self._lib, self._handle
        if self._streaming and lib is not None and handle:
            with contextlib.suppress(Exception):
                lib.hackrf_stop_rx(handle)
        self._streaming = False

    def _open_sync(self) -> None:
        lib, lib_path = _load_lib()
        self._lib = lib
        self._lib_path = lib_path
        dl = lib.hackrf_device_list()
        if not dl:
            raise RuntimeError("No HackRF SDR device found (USB 1d50:6089)")
        handle = C.c_void_p()
        chosen_idx = -1
        chosen_serial = ""
        chosen_board_pid = 0
        try:
            d = dl.contents
            count = max(0, int(d.devicecount))
            if count <= 0:
                raise RuntimeError("No HackRF SDR device found (USB 1d50:6089)")
            for i in range(count):
                serial = ""
                if d.serial_numbers:
                    raw = d.serial_numbers[i]
                    if raw:
                        serial = raw.decode("utf-8", "replace").strip()
                pid = int(d.usb_board_ids[i]) if d.usb_board_ids else 0
                if self._serial:
                    if serial.lower() != self._serial.lower():
                        continue
                chosen_idx, chosen_serial, chosen_board_pid = i, serial, pid
                break
            if chosen_idx < 0:
                raise RuntimeError(f"HackRF SDR with serial {self._serial!r} not found")
            rc = int(lib.hackrf_device_list_open(dl, chosen_idx, C.byref(handle)))
            if rc != 0 or not handle:
                raise RuntimeError(f"HackRF open failed: {_error_text(lib, rc)}")
        finally:
            with contextlib.suppress(Exception):
                lib.hackrf_device_list_free(dl)
        self._handle = handle
        try:
            board_id = C.c_uint8(0xFF)
            with self._ctrl_lock:
                with contextlib.suppress(Exception):
                    lib.hackrf_board_id_read(handle, C.byref(board_id))
            board = _board_name(lib, int(board_id.value))
            version = C.create_string_buffer(128)
            with self._ctrl_lock:
                with contextlib.suppress(Exception):
                    lib.hackrf_version_string_read(handle, version, 127)
            fw = version.value.decode("utf-8", "replace").strip()
            if chosen_serial:
                self._serial = chosen_serial
            if self._serial:
                self.info.id = f"hackrf-{self._serial}"
            self.info.name = f"{board} {self._serial}".strip() if self._serial else board
            self.info.tuner = board
            self.info.driver = "hackrf"
            self.info.min_freq = _MIN_FREQ
            self.info.max_freq = _MAX_FREQ
            self.info.max_sample_rate = _MAX_RATE
            self.max_sample_rate = _MAX_RATE
            self._apply_rate_metadata(self.sample_rate)
            with self._ctrl_lock:
                rc = int(lib.hackrf_set_sample_rate(handle, float(self.sample_rate)))
                if rc != 0:
                    raise RuntimeError(
                        f"HackRF set sample rate failed: {_error_text(lib, rc)}"
                    )
                freq = int(self._freq or 100_000_000)
                rc = int(lib.hackrf_set_freq(handle, C.c_uint64(freq)))
                if rc != 0:
                    raise RuntimeError(f"HackRF set freq failed: {_error_text(lib, rc)}")
            self._freq = freq
            self._apply_gain_sync(self._gain_db)
            self._apply_hardware_options_sync()
            self.info.gain_db = (
                round(float(self._gain_db), 1) if self._gain_db is not None else None
            )
            self._start_rx_sync()
            self._opened = True
            self.info.connected = True
            log.info(
                "connected to HackRF: %s (fw %s, serial %s, %.3f MS/s, %s)",
                self.info.name, fw or "?", self._serial,
                self.sample_rate / 1e6, self._lib_path,
            )
        except BaseException:
            with contextlib.suppress(Exception):
                self._stop_rx_sync()
            if self._handle:
                with contextlib.suppress(Exception):
                    lib.hackrf_close(self._handle)
                self._handle = None
            self._opened = False
            raise

    def _close_sync(self) -> None:
        lib, handle = self._lib, self._handle
        self._stop_rx_sync()
        if lib is not None and handle:
            with contextlib.suppress(Exception):
                lib.hackrf_close(handle)
        self._handle = None
        self._streaming = False
        self._opened = False
        with self._rx_lock:
            self._rx_chunks.clear()
            self._rx_bytes = 0

    # -- lifecycle -------------------------------------------------------
    async def open(self) -> None:
        if self._opened and self._handle:
            return
        self._closing = False
        self._stream_fail = None
        self._stream_loop = asyncio.get_running_loop()
        self._stream_event = asyncio.Event()
        self._read_lock = asyncio.Lock()
        self._reset_iq_state()
        try:
            await asyncio.to_thread(self._open_sync)
        except Exception:
            await asyncio.to_thread(self._close_sync)
            self.info.connected = False
            self._stream_event = None
            self._stream_loop = None
            raise

    async def close(self) -> None:
        if self._closing and not self._handle:
            return
        self._closing = True
        self.info.connected = False
        self._opened = False
        await asyncio.to_thread(self._close_sync)
        self._stream_event = None
        self._stream_loop = None
        self._read_lock = None
        self._closing = False
        self._freq = 0
        self._offset_hz = 0.0
        self._mix_phase = 0.0
        self._reset_iq_state()
        self._reset_spectrum_filters()

    # -- tuning / controls ----------------------------------------------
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
            lib, handle = self._lib, self._handle
            if lib is not None and handle:
                with self._ctrl_lock:
                    rc = int(lib.hackrf_set_freq(handle, C.c_uint64(new_freq)))
                if rc != 0:
                    raise RuntimeError(f"HackRF set freq failed: {_error_text(lib, rc)}")

    async def set_gain(self, db: float | None) -> bool:
        if db is None:
            self._gain_db = None
        else:
            try:
                value = float(db)
            except (TypeError, ValueError):
                return False
            if not math.isfinite(value):
                return False
            self._gain_db = max(0.0, min(50.0, value))
        self._lna_db, self._vga_db, amp = self._gain_values(self._gain_db)
        self._amp = bool(amp)
        self.info.gain_db = round(self._gain_db, 1) if self._gain_db is not None else None
        if self._opened and self._handle:
            try:
                await asyncio.to_thread(self._apply_gain_sync, self._gain_db)
            except Exception as exc:  # noqa: BLE001
                log.warning("HackRF gain apply failed: %s", exc)
                return False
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
        if not self._opened or not self._handle:
            self._apply_rate_metadata(target)
            self._reset_iq_state()
            self._filter_cache.clear()
            return True
        lib, handle = self._lib, self._handle
        try:
            with self._ctrl_lock:
                rc = int(lib.hackrf_set_sample_rate(handle, float(target)))
                if rc == 0 and self._baseband_filter_hz is not None:
                    rc = int(lib.hackrf_set_baseband_filter_bandwidth(
                        handle, int(self._baseband_filter_hz)
                    ))
            if rc != 0:
                log.warning("HackRF rejected rate %s: %s", target, _error_text(lib, rc))
                return False
        except Exception as exc:  # noqa: BLE001
            log.warning("HackRF set rate %s failed: %s", target, exc)
            return False
        self._apply_rate_metadata(target)
        self._reset_iq_state()
        self._reset_spectrum_filters()
        self._filter_cache.clear()
        return True

    # -- streaming -------------------------------------------------------
    async def _take_raw_chunk(self) -> bytes:
        need = self._chunk_bytes
        while True:
            if self._stream_fail:
                raise ConnectionError(self._stream_fail)
            if not self._handle or not self._opened:
                raise ConnectionError("HackRF device is not open")
            ev = self._stream_event
            data: bytes | None = None
            with self._rx_lock:
                if self._rx_bytes >= need and self._rx_chunks:
                    buf = bytearray(need)
                    got = 0
                    while got < need and self._rx_chunks:
                        chunk = self._rx_chunks.popleft()
                        take = min(len(chunk), need - got)
                        buf[got:got + take] = chunk[:take]
                        got += take
                        if take < len(chunk):
                            self._rx_chunks.appendleft(chunk[take:])
                    self._rx_bytes = max(0, self._rx_bytes - got)
                    data = bytes(buf)
                elif ev is not None:
                    ev.clear()
            if data is not None:
                await asyncio.sleep(0)
                return data
            if ev is None:
                raise ConnectionError("HackRF stream unavailable")
            try:
                await asyncio.wait_for(ev.wait(), timeout=1.0)
            except asyncio.TimeoutError as exc:
                if self._stream_fail:
                    raise ConnectionError(self._stream_fail) from exc
                raise ConnectionError("HackRF stream timeout") from exc

    @staticmethod
    def _raw_to_iq(raw: bytes) -> np.ndarray:
        arr = np.frombuffer(raw, dtype=np.int8)
        n = (arr.size // 2) * 2
        if n <= 0:
            return np.zeros(0, dtype=np.complex64)
        f = arr[:n].astype(np.float32)
        f *= np.float32(1.0 / _ADC_SCALE)
        return f.view(np.complex64)

    @staticmethod
    def _signed_to_cu8(raw: bytes) -> bytes:
        arr = np.frombuffer(raw, dtype=np.uint8)
        n = (arr.size // 2) * 2
        if n <= 0:
            return b""
        return (arr[:n] ^ np.uint8(0x80)).tobytes()

    async def read(self) -> AudioChunk:
        if not self._opened:
            raise RuntimeError("HackRF device is not open")
        raw = await self._take_raw_chunk()

        def _process():
            iq = self._raw_to_iq(raw)
            if not len(iq):
                return None
            # HackRF is zero-IF: the MAX2837/MAX5864 chain leaves a strong DC
            # offset at the LO frequency.  Without this block the spectrum shows a
            # saturated ~60 kHz white stripe at the centre (and the waterfall
            # burns out), so remove the per-block complex mean before DSP.
            iq -= np.complex64(iq.mean())
            raw_iq = iq if self._wideband_iq else None
            chunk = self._demod_iq(iq)
            if raw_iq is not None:
                chunk.raw_iq = raw_iq
                chunk.raw_iq_scale = 1.0
            if self.want_iq_cu8:
                chunk.iq_cu8 = self._signed_to_cu8(raw)
            return chunk

        chunk = await run_dsp_thread(_process)
        if chunk is None:
            raise ConnectionError("HackRF stream empty")
        return chunk

    async def skip(self) -> None:
        with self._rx_lock:
            self._rx_chunks.clear()
            self._rx_bytes = 0
        await asyncio.sleep(0.02)

    async def drain(self, quiet: float = 0.02, budget: float = 0.08) -> int:
        discarded = 0
        end = time.monotonic() + max(0.02, min(0.08, float(budget)))
        while time.monotonic() < end:
            await asyncio.sleep(0.008)
            with self._rx_lock:
                discarded += self._rx_bytes
                self._rx_chunks.clear()
                self._rx_bytes = 0
        return discarded
