# SPDX-License-Identifier: GPL-3.0-or-later
"""RigExpert Fobos SDR backend through libusb (agile firmware / rev 2-4).

The Fobos SDR stream is a vendor-specific bulk endpoint on USB
``16d0:132e``.  The wire protocol used here is the public "agile" protocol
(also implemented by RigExpert's ``libfobos-sdr-agile``): vendor control
requests configure the receiver and start/stop streaming, and endpoint
``0x81`` delivers packs of 4096 interleaved 14-bit I/Q samples.

Only ``libusb-1.0`` is required (bundled on Windows with rtl_tcp, the system
library on Linux).  The received blocks are converted to complex64 and fed to
the same numpy DSP as the rtl_tcp / SDRplay backends.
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
from collections import deque
from pathlib import Path

import numpy as np

from .. import config
from ..models import SdrInfo
from .base import parse_option_int, run_dsp_thread
from .rtltcp import RtltcpDevice

log = logging.getLogger(__name__)

FOBOS_VENDOR = 0x16D0
FOBOS_PRODUCT = 0x132E
FOBOS_BCD_AGILE = 0x0101

# Vendor requests / commands (see libfobos-sdr-agile fobos_sdr source).
_REQ_OUT = 0x40
_REQ_IN = 0xC0
_REQ_RESET = 0xE0
_REQ_COMMAND = 0xE1
_REQ_INFO = 0xE8

_CMD_OPEN = 0x00
_CMD_CLOSE = 0x01
_CMD_START = 0x02
_CMD_STOP = 0x03
_CMD_SET_FREQUENCY = 0x10
_CMD_SET_SAMPLE_RATE = 0x11
_CMD_SET_BANDWIDTH = 0x12
_CMD_SET_AUTO_BANDWIDTH = 0x13
_FILTER_PRESETS = (
    500_000, 1_000_000, 1_500_000, 2_000_000, 2_400_000, 3_200_000,
    4_000_000, 5_000_000, 6_000_000, 7_000_000, 8_000_000, 10_000_000,
    12_500_000, 16_000_000, 20_000_000, 25_000_000, 32_000_000,
    40_000_000, 50_000_000,
)
_CMD_SET_LNA = 0x22
_CMD_SET_VGA = 0x23

_INFO_HW_REVISION = 0
_INFO_FW_VERSION = 1
_INFO_FW_BUILD = 2

_EP_BULK_IN = 0x81
_PACK_SAMPLES = 4096
_PACK_UNIT = 2 * _PACK_SAMPLES          # a USB transfer carries an even number of packs
_USB_WORD_MASK = 0x3FFF
_USB_FLAG_IQ = 0x8000
_USB_FLAG_ORDER = 0x4000
_ADC_MIDSCALE = 8192.0
_CONTROL_TIMEOUT_MS = 300
_BULK_TIMEOUT_MS = 250
_USB_TRANSFER_SAMPLES = 524288          # 2 MiB per bulk transfer, multiple of 8192
_ASYNC_TRANSFER_COUNT = 8               # keep several bulk reads in flight (USB3 needs it)
_MAX_BUFFER_SECONDS = 1.0

if os.name == "nt":
    _UsbCallbackType = C.WINFUNCTYPE(None, C.c_void_p)
else:
    _UsbCallbackType = C.CFUNCTYPE(None, C.c_void_p)


class _Timeval(C.Structure):
    _fields_ = [("tv_sec", C.c_long), ("tv_usec", C.c_long)]


class _UsbTransfer(C.Structure):
    _fields_ = [
        ("dev_handle", C.c_void_p),
        ("flags", C.c_uint8),
        ("endpoint", C.c_uint8),
        ("type", C.c_uint8),
        ("timeout", C.c_uint),
        ("status", C.c_int),
        ("length", C.c_int),
        ("actual_length", C.c_int),
        ("callback", C.c_void_p),
        ("user_data", C.c_void_p),
        ("buffer", C.c_void_p),
        ("num_iso_packets", C.c_int),
    ]

# Hardware limits by major board revision (from pyfobos / libfobos-sdr-agile).
_LIMITS: dict[int, dict] = {
    2: {
        "min_freq": 50_000_000,
        "max_freq": 6_000_000_000,
        "min_rate": 8_000_000,
        "max_rate": 50_000_000,
        "rates": (8_000_000, 10_000_000, 12_500_000, 16_000_000, 20_000_000,
                  25_000_000, 32_000_000, 40_000_000, 50_000_000),
        "lna_db": (0, 0, 16, 33),       # codes 0..3
        "vga_max_code": 31,             # 0..62 dB in 2 dB steps
    },
    3: {
        "min_freq": 50_000_000,
        "max_freq": 6_000_000_000,
        "min_rate": 8_000_000,
        "max_rate": 50_000_000,
        "rates": (8_000_000, 10_000_000, 12_500_000, 16_000_000, 20_000_000,
                  25_000_000, 32_000_000, 40_000_000, 50_000_000),
        "lna_db": (0, 0, 16, 33),
        "vga_max_code": 31,
    },
    4: {
        "min_freq": 50_000_000,
        "max_freq": 8_800_000_000,
        "min_rate": 8_000_000,
        "max_rate": 64_000_000,
        "rates": (),
        "lna_db": (0, 0, 16, 33),
        "vga_max_code": 31,
    },
}

# USB 2.x links cannot sustain Fobos streams above 20 MS/s: the receiver
# hangs on all operating systems when asked for 25+ MS/s on a USB 2 port.
FOBOS_USB2_MAX_RATE = 20_000_000


def usb_link_is_usb2(speed: int, bcd_usb: int) -> bool:
    """True when libusb reports a USB 2.x (or slower) link speed.

    libusb speeds: 0 unknown, 1 low, 2 full, 3 high (USB 2), 4 super
    (USB 3), 5 super+.  If the speed is unknown, a USB <3.0 device
    descriptor is treated as USB 2.
    """
    try:
        sp = int(speed)
    except (TypeError, ValueError):
        sp = 0
    if sp in (1, 2, 3):
        return True
    if sp <= 0:
        try:
            return int(bcd_usb) < 0x0300
        except (TypeError, ValueError):
            return False
    return False


def limits_for_usb_link(limits: dict, speed: int, bcd_usb: int) -> dict:
    """Cap Fobos sample rate to 20 MS/s on a USB 2.x link."""
    if not usb_link_is_usb2(speed, bcd_usb):
        return limits
    out = dict(limits)
    out["max_rate"] = min(int(out.get("max_rate", FOBOS_USB2_MAX_RATE)), FOBOS_USB2_MAX_RATE)
    rates = tuple(
        int(r) for r in (out.get("rates") or ()) if 0 < int(r) <= out["max_rate"]
    )
    out["rates"] = rates
    return out


# ---------------------------------------------------------------------------
# libusb binding
# ---------------------------------------------------------------------------
class _DeviceDescriptor(C.Structure):
    _fields_ = [
        ("bLength", C.c_uint8),
        ("bDescriptorType", C.c_uint8),
        ("bcdUSB", C.c_uint16),
        ("bDeviceClass", C.c_uint8),
        ("bDeviceSubClass", C.c_uint8),
        ("bDeviceProtocol", C.c_uint8),
        ("bMaxPacketSize0", C.c_uint8),
        ("idVendor", C.c_uint16),
        ("idProduct", C.c_uint16),
        ("bcdDevice", C.c_uint16),
        ("iManufacturer", C.c_uint8),
        ("iProduct", C.c_uint8),
        ("iSerialNumber", C.c_uint8),
        ("bNumConfigurations", C.c_uint8),
    ]


_USB_LOCK = threading.Lock()
_USB_LIB = None
_USB_PATH: str | None = None
_USB_DLL_DIRS: list = []


def _libusb_candidates() -> list[str]:
    out: list[str] = []
    env = str(os.environ.get("SDRSCAN_FOBOS_LIBUSB", "") or "").strip()
    if env:
        out.append(env)
    if os.name == "nt":
        names = ("libusb-1.0.dll",)
        roots: list[Path] = []
        with contextlib.suppress(Exception):
            roots.append(Path(sys.executable).resolve().parent)
            if getattr(sys, "frozen", False):
                roots.append(Path(getattr(sys, "_MEIPASS", "")))
        with contextlib.suppress(Exception):
            roots.append(Path(config.PROJECT_DIR))
            roots.append(Path(config.SERVER_DIR))
            roots.append(Path(config.CORE_DIR))
        with contextlib.suppress(Exception):
            exe = str(getattr(config, "RTL_TCP_EXE", "") or "").strip()
            if exe:
                roots.append(Path(exe).expanduser().resolve().parent)
        subs = [
            Path("."),
            Path("vendor") / "windows-rtlsdr",
            Path("windows-rtlsdr"),
            Path("vendor"),
            Path("windows-rtlsdr") / "vendor",
        ]
        seen: set[str] = set()
        for root in roots:
            for sub in subs:
                for name in names:
                    candidate = (root / sub / name)
                    key = str(candidate).lower()
                    if key not in seen:
                        seen.add(key)
                        out.append(str(candidate))
        out += ["libusb-1.0.dll"]
    else:
        with contextlib.suppress(Exception):
            found = ctypes.util.find_library("usb-1.0")
            if found:
                out.append(found)
        out += [
            "libusb-1.0.so.0",
            "/usr/lib/x86_64-linux-gnu/libusb-1.0.so.0",
            "/usr/lib/aarch64-linux-gnu/libusb-1.0.so.0",
            "/usr/lib/libusb-1.0.so.0",
            "/usr/local/lib/libusb-1.0.so.0",
            "libfobosusb.so",
        ]
    return out


def _bind_libusb(lib) -> None:
    lib.libusb_init.argtypes = [C.POINTER(C.c_void_p)]
    lib.libusb_init.restype = C.c_int
    lib.libusb_exit.argtypes = [C.c_void_p]
    lib.libusb_exit.restype = None
    lib.libusb_get_device_list.argtypes = [
        C.c_void_p, C.POINTER(C.POINTER(C.c_void_p))
    ]
    lib.libusb_get_device_list.restype = C.c_ssize_t
    lib.libusb_free_device_list.argtypes = [C.POINTER(C.c_void_p), C.c_int]
    lib.libusb_free_device_list.restype = None
    lib.libusb_get_device_descriptor.argtypes = [
        C.c_void_p, C.POINTER(_DeviceDescriptor)
    ]
    lib.libusb_get_device_descriptor.restype = C.c_int
    if hasattr(lib, "libusb_get_device_speed"):
        lib.libusb_get_device_speed.argtypes = [C.c_void_p]
        lib.libusb_get_device_speed.restype = C.c_int
    lib.libusb_open.argtypes = [C.c_void_p, C.POINTER(C.c_void_p)]
    lib.libusb_open.restype = C.c_int
    lib.libusb_close.argtypes = [C.c_void_p]
    lib.libusb_close.restype = None
    lib.libusb_claim_interface.argtypes = [C.c_void_p, C.c_int]
    lib.libusb_claim_interface.restype = C.c_int
    lib.libusb_release_interface.argtypes = [C.c_void_p, C.c_int]
    lib.libusb_release_interface.restype = C.c_int
    lib.libusb_clear_halt.argtypes = [C.c_void_p, C.c_ubyte]
    lib.libusb_clear_halt.restype = C.c_int
    lib.libusb_control_transfer.argtypes = [
        C.c_void_p, C.c_uint8, C.c_uint8, C.c_uint16, C.c_uint16,
        C.c_void_p, C.c_uint16, C.c_uint,
    ]
    lib.libusb_control_transfer.restype = C.c_int
    lib.libusb_bulk_transfer.argtypes = [
        C.c_void_p, C.c_ubyte, C.c_void_p, C.c_int,
        C.POINTER(C.c_int), C.c_uint,
    ]
    lib.libusb_bulk_transfer.restype = C.c_int
    lib.libusb_alloc_transfer.argtypes = [C.c_int]
    lib.libusb_alloc_transfer.restype = C.c_void_p
    lib.libusb_free_transfer.argtypes = [C.c_void_p]
    lib.libusb_free_transfer.restype = None
    lib.libusb_submit_transfer.argtypes = [C.c_void_p]
    lib.libusb_submit_transfer.restype = C.c_int
    lib.libusb_cancel_transfer.argtypes = [C.c_void_p]
    lib.libusb_cancel_transfer.restype = C.c_int
    lib.libusb_handle_events_timeout_completed.argtypes = [
        C.c_void_p, C.POINTER(_Timeval), C.POINTER(C.c_int),
    ]
    lib.libusb_handle_events_timeout_completed.restype = C.c_int
    lib.libusb_get_string_descriptor_ascii.argtypes = [
        C.c_void_p, C.c_uint8, C.c_char_p, C.c_int,
    ]
    lib.libusb_get_string_descriptor_ascii.restype = C.c_int
    with contextlib.suppress(AttributeError):
        lib.libusb_error_name.argtypes = [C.c_int]
        lib.libusb_error_name.restype = C.c_char_p


def find_fobos_libusb() -> str | None:
    """Return the path of a loadable libusb-1.0 library."""
    global _USB_LIB, _USB_PATH
    with _USB_LOCK:
        if _USB_LIB is not None and _USB_PATH is not None:
            return _USB_PATH
        for candidate in _libusb_candidates():
            if not candidate:
                continue
            p = Path(candidate)
            if p.is_absolute() and not p.is_file():
                continue
            try:
                if os.name == "nt":
                    with contextlib.suppress(Exception):
                        _USB_DLL_DIRS.append(os.add_dll_directory(str(p.resolve().parent)))
                    lib = C.WinDLL(str(p))
                else:
                    lib = C.CDLL(candidate)
                _bind_libusb(lib)
            except Exception:  # noqa: BLE001
                continue
            _USB_LIB = lib
            _USB_PATH = candidate
            return candidate
    return None


def _load_libusb():
    if find_fobos_libusb() is None:
        raise RuntimeError(
            "libusb-1.0 not found (libusb-1.0.dll / libusb-1.0.so.0); "
            "it is bundled with rtl_tcp on Windows and installed on Linux"
        )
    assert _USB_LIB is not None
    return _USB_LIB, str(_USB_PATH or "")


def _usb_error(lib, rc: int) -> str:
    try:
        text = lib.libusb_error_name(rc)
        if text:
            return f"{text.decode('ascii', 'replace')} ({rc})"
    except Exception:  # noqa: BLE001
        pass
    return f"libusb error {rc}"


def _read_string(lib, handle, index: int) -> str:
    if not index:
        return ""
    buf = C.create_string_buffer(128)
    try:
        rc = lib.libusb_get_string_descriptor_ascii(handle, index, buf, 127)
        if rc > 0:
            return buf.value.decode("utf-8", "replace").strip()
    except Exception:  # noqa: BLE001
        pass
    return ""


def _enumerate_fobos_raw(lib) -> list[dict]:
    """Enumerate Fobos USB devices.  Must be called with a live libusb lib."""
    out: list[dict] = []
    ctx = C.c_void_p()
    if lib.libusb_init(C.byref(ctx)) != 0:
        return out
    try:
        lst = C.POINTER(C.c_void_p)()
        count = lib.libusb_get_device_list(ctx, C.byref(lst))
        if count <= 0:
            return out
        try:
            for i in range(int(count)):
                desc = _DeviceDescriptor()
                if lib.libusb_get_device_descriptor(lst[i], C.byref(desc)) != 0:
                    continue
                if (desc.idVendor, desc.idProduct) != (FOBOS_VENDOR, FOBOS_PRODUCT):
                    continue
                item = {
                    "index": len(out),
                    "bcd": int(desc.bcdDevice),
                    "serial": "",
                    "manufacturer": "",
                    "product": "Fobos SDR",
                    "agile": int(desc.bcdDevice) == FOBOS_BCD_AGILE,
                }
                h = C.c_void_p()
                if lib.libusb_open(lst[i], C.byref(h)) == 0:
                    item["serial"] = _read_string(lib, h, desc.iSerialNumber)
                    item["manufacturer"] = _read_string(lib, h, desc.iManufacturer)
                    item["product"] = _read_string(lib, h, desc.iProduct) or item["product"]
                    lib.libusb_close(h)
                out.append(item)
        finally:
            lib.libusb_free_device_list(lst, 1)
    finally:
        lib.libusb_exit(ctx)
    return out


def list_fobos_devices() -> list[dict]:
    """Connected Fobos SDR receivers (empty if libusb/device is unavailable)."""
    try:
        lib, _ = _load_libusb()
        return _enumerate_fobos_raw(lib)
    except Exception as exc:  # noqa: BLE001 - discovery must never break startup
        log.debug("Fobos enumeration failed: %s", exc)
        return []


def _parse_hw_major(text: str) -> int:
    raw = str(text or "").strip().split(".", 1)[0]
    digits = "".join(ch for ch in raw if ch.isdigit())
    try:
        return int(digits) if digits else 3
    except ValueError:
        return 3


def _convert_raw_iq(raw: bytes, dc_remove: bool = True) -> np.ndarray:
    """Convert raw Fobos packs (uint16 words) to complex64 normalized IQ."""
    words = np.frombuffer(raw, dtype="<u2")
    sample_words = (words.size // 2) * 2
    if sample_words <= 0:
        return np.zeros(0, dtype=np.complex64)
    pairs = words[:sample_words].reshape(-1, 2)
    first = int(pairs[0, 0] & pairs[0, 1] & (_USB_FLAG_IQ | _USB_FLAG_ORDER))
    i_word = 0 if (first & _USB_FLAG_IQ) else 1
    second_first = bool(first & _USB_FLAG_ORDER)
    if second_first:
        packs = pairs.reshape(-1, _PACK_SAMPLES, 2)
        if len(packs) >= 2:
            count = len(packs) // 2
            packed = packs[: count * 2].reshape(count, 2, _PACK_SAMPLES, 2)
            packs = np.concatenate(
                [packed[:, ::-1].reshape(-1, _PACK_SAMPLES, 2), packs[count * 2:]],
                axis=0,
            )
        pairs = packs.reshape(-1, 2)
    # Interleaved float32 [Iword, Qword] (then swapped if the IQ flag says
    # Q comes first) maps directly to complex64 memory layout.
    vals = pairs & np.uint16(_USB_WORD_MASK)
    f = vals.astype(np.float32)
    f -= np.float32(_ADC_MIDSCALE)
    f *= np.float32(1.0 / _ADC_MIDSCALE)
    if i_word:
        f = f[:, ::-1].copy()
    iq_view = f.reshape(-1, 2)
    if dc_remove:
        # Remove the residual DC offset of the zero-IF front-end.  This is
        # the same DC-blocking purpose as libfobos' software DC filter; it
        # keeps the centre spike from hiding weak signals near the LO.
        iq_view[:, 0] -= iq_view[:, 0].mean()
        iq_view[:, 1] -= iq_view[:, 1].mean()
    return f.view(np.complex64).ravel()


def _iq_to_cu8(iq: np.ndarray) -> bytes:
    if not len(iq):
        return b""
    buf = np.empty((len(iq), 2), dtype=np.float32)
    buf[:, 0] = iq.real
    buf[:, 1] = iq.imag
    buf *= np.float32(127.5)
    buf += np.float32(127.5)
    np.clip(buf, 0.0, 255.0, out=buf)
    return buf.astype(np.uint8).tobytes()


class FobosDevice(RtltcpDevice):
    """RigExpert Fobos SDR (hw rev 2.x/3.x with agile firmware, rev 4.x)."""

    def __init__(
        self,
        dev_id: str = "fobos0",
        sample_rate: int = 8_000_000,
        gain: float | None = None,
        serial: str = "",
    ) -> None:
        rate = max(8_000_000, min(64_000_000, int(sample_rate or 8_000_000)))
        super().__init__("fobos", 0, dev_id=dev_id, sample_rate=rate, gain=None)
        self.info = SdrInfo(
            id=dev_id,
            name="Fobos SDR",
            driver="fobos",
            min_freq=50_000_000,
            max_freq=8_800_000_000,
            sample_rate=rate,
            tuner="Fobos SDR",
            max_sample_rate=50_000_000,
            gain_db=round(float(gain), 1) if gain is not None else None,
        )
        self._serial = str(serial or "").strip()
        self._hw_major = 3
        self._hw_revision = ""
        self._fw_version = ""
        self._fw_build = ""
        self._manufacturer = "RigExpert"
        self._product = "Fobos SDR"
        self._limits = _LIMITS[3]
        self._usb_speed = 0
        self._usb2_limited = False
        self.min_sample_rate = 8_000_000
        self.max_sample_rate = 50_000_000
        self._gain_db = float(gain) if gain is not None else None
        self._lna_code, self._vga_code = self._gain_codes(self._gain_db)
        self._baseband_filter_hz: int | None = None
        self._lib = None
        self._lib_path = ""
        self._ctx = None
        self._handle = None
        self._control_lock = threading.Lock()
        self._stream_lock = threading.Lock()
        self._stream_buf = bytearray()
        self._stream_event: asyncio.Event | None = None
        self._stream_loop: asyncio.AbstractEventLoop | None = None
        self._reader_thread: threading.Thread | None = None
        self._reader_stop = threading.Event()
        self._reader_generation = 0
        self._async_transfers: list = []
        self._async_buffers: list = []
        self._async_cb = None
        self._async_active = 0
        self._async_abort = False
        self._async_lock = threading.Lock()
        self._async_ready: deque[tuple[int, int]] = deque()
        self._async_ready_bytes = 0
        self._async_inflight: list[bool] = []
        self._read_lock: asyncio.Lock | None = None
        self._stream_fail: str | None = None
        self._closing = False
        self._opened = False
        self._io_lock = threading.Lock()
        self._input_iq_scale = float(_ADC_MIDSCALE)
        self._spectrum_power_scale = 1.0 / (_ADC_MIDSCALE * _ADC_MIDSCALE)
        self._spectrum_emit_every = 5
        self._chunk_samples = 8192
        self._chunk_bytes = self._chunk_samples * 4
        self._conv_words = np.empty((0, 2), dtype=np.uint16)
        self._conv_f = np.empty((0, 2), dtype=np.float32)
        self.want_iq_cu8 = False
        self._wideband_iq = False
        self._set_rate_sizes(rate)

    # -- geometry / rate helpers ----------------------------------------
    def _set_rate_sizes(self, rate: int) -> None:
        rate = max(8_000_000, int(rate))
        # One USB transfer is ~13 ms at every sample rate: choose an even
        # number of 4096-sample packs (8192-sample units).  Five chunks then
        # make a ~66 ms spectrum frame, so the waterfall scrolls at a constant
        # ~15 fps across 8..64 MS/s instead of speeding up with the span.
        units = max(1, min(128, int(round(rate / 614_400.0))))
        transfer = units * 8192
        self._transfer_samples = transfer
        samples = transfer
        self._chunk_samples = samples
        self._chunk_bytes = samples * 4
        self._block = self._chunk_bytes

    def normalize_sample_rate(self, hz: int) -> int:
        """Nearest hardware-supported sample rate (fixed list on rev 2/3)."""
        try:
            value = int(hz)
        except (TypeError, ValueError):
            value = self._limits["min_rate"]
        value = max(int(self._limits["min_rate"]), min(int(self._limits["max_rate"]), value))
        max_rate = int(self._limits["max_rate"])
        rates = tuple(
            int(r) for r in (self._limits.get("rates") or ()) if int(r) <= max_rate
        )
        if rates:
            return min(rates, key=lambda r: abs(r - value))
        return value

    def rate_for_bounds(self, hz: int) -> int:
        return self.normalize_sample_rate(hz)

    def _apply_rate_metadata(self, rate: int) -> None:
        self.sample_rate = int(rate)
        self.info.sample_rate = int(rate)
        self.info.max_sample_rate = int(self._limits["max_rate"])
        self.max_sample_rate = int(self._limits["max_rate"])
        self._set_rate_sizes(rate)

    # -- low-level USB ---------------------------------------------------
    def _send_cmd(self, cmd: int, arg: int = 0, *, ignore_errors: bool = False) -> int:
        lib, handle = self._lib, self._handle
        if lib is None or not handle:
            if ignore_errors:
                return -1
            raise RuntimeError("Fobos device is not open")
        with self._control_lock:
            rc = lib.libusb_control_transfer(
                handle, _REQ_OUT, _REQ_COMMAND, int(cmd), int(arg & 0xFFFF),
                None, 0, _CONTROL_TIMEOUT_MS,
            )
        if rc < 0:
            if ignore_errors:
                return rc
            raise RuntimeError(f"Fobos command 0x{cmd:02x}: {_usb_error(lib, rc)}")
        return 0

    def _send_u64(self, cmd: int, value: int, *, ignore_errors: bool = False) -> int:
        lib, handle = self._lib, self._handle
        if lib is None or not handle:
            if ignore_errors:
                return -1
            raise RuntimeError("Fobos device is not open")
        payload = C.create_string_buffer(int(value).to_bytes(8, "little", signed=False), 8)
        with self._control_lock:
            rc = lib.libusb_control_transfer(
                handle, _REQ_OUT, _REQ_COMMAND, int(cmd), 0,
                payload, 8, _CONTROL_TIMEOUT_MS,
            )
        if rc < 0 or rc != 8:
            if ignore_errors:
                return -1 if rc < 0 else rc
            msg = _usb_error(lib, rc) if rc < 0 else f"short control transfer ({rc}/8)"
            raise RuntimeError(f"Fobos command 0x{cmd:02x}: {msg}")
        return 0

    def _read_info(self, which: int) -> str:
        lib, handle = self._lib, self._handle
        if lib is None or not handle:
            return ""
        buf = C.create_string_buffer(64)
        with self._control_lock:
            rc = lib.libusb_control_transfer(
                handle, _REQ_IN, _REQ_INFO, int(which), 0,
                buf, 63, _CONTROL_TIMEOUT_MS,
            )
        if rc <= 0:
            return ""
        return buf.value.decode("utf-8", "replace").strip()

    def _gain_codes(self, db: float | None) -> tuple[int, int]:
        """Map the UI's 0..50 dB gain to (LNA code 0..3, VGA code 0..31)."""
        if db is None:
            # Fobos agile has no hardware AGC.  LNA 0 + VGA 16 (the old
            # default) gave only ~18 dB on fw 3.0.2 and looked like a dead
            # receiver; use the same high-gain point as the 50 dB end of the
            # slider (LNA +33 dB, VGA +16 dB, ~49 dB total).
            return 3, 8
        target = max(0.0, min(50.0, float(db)))
        lna_db = self._limits.get("lna_db", (0, 0, 16, 33))
        if target >= 33.0:
            code, base = 3, float(lna_db[3])
        elif target >= 16.0:
            code, base = 2, float(lna_db[2])
        else:
            code, base = 0, float(lna_db[0])
        vga = int(round((target - base) / 2.0))
        vga = max(0, min(int(self._limits.get("vga_max_code", 31)), vga))
        return code, vga

    def _apply_gain_sync(self, db: float | None = None) -> bool:
        code, vga = int(self._lna_code), int(self._vga_code)
        self._send_cmd(_CMD_SET_LNA, code, ignore_errors=True)
        self._send_cmd(_CMD_SET_VGA, vga, ignore_errors=True)
        return True

    def _baseband_filter_choices(self) -> list[int]:
        max_rate = int(self._limits.get("max_rate", 50_000_000))
        limit = int(max_rate * 0.9)
        choices = [int(v) for v in _FILTER_PRESETS if int(v) <= limit]
        current = self._baseband_filter_hz
        if current is not None and current not in choices:
            choices.append(int(current))
        return sorted(set(choices)) or [limit]

    def hardware_options(self) -> dict:
        return {
            "baseband_filter_hz": self._baseband_filter_hz,
            "baseband_filter_supported": True,
            "baseband_filter_choices": self._baseband_filter_choices(),
        }

    def _apply_filter_sync(self) -> None:
        if self._baseband_filter_hz is None:
            self._send_u64(_CMD_SET_AUTO_BANDWIDTH, int(0.9 * 1024))
        else:
            self._send_u64(_CMD_SET_BANDWIDTH, int(self._baseband_filter_hz))

    async def set_hardware_option(self, key: str, value: object) -> bool:
        if str(key or "").strip().lower() != "baseband_filter_hz":
            return False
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
            parsed = parse_option_int(value, 100_000, 64_000_000)
            if parsed is None:
                return False
        self._baseband_filter_hz = parsed
        if self._opened and self._handle:
            try:
                await asyncio.to_thread(self._apply_filter_sync)
            except Exception as exc:  # noqa: BLE001
                log.warning("Fobos filter apply failed: %s", exc)
                return False
        self._reset_spectrum_filters()
        return True

    def gain_profile(self) -> dict:
        lna_values = tuple(self._limits.get("lna_db", (0, 0, 16, 33)))
        code = max(0, min(len(lna_values) - 1, int(self._lna_code)))
        vga_max = int(self._limits.get("vga_max_code", 31))
        return {
            "lna_db": round(float(lna_values[code]), 1),
            "vga_db": round(float(self._vga_code) * 2.0, 1),
            "amp": False,
            "lna_choices": sorted({round(float(x), 1) for x in lna_values}),
            "vga_min": 0.0,
            "vga_max": round(float(vga_max) * 2.0, 1),
            "vga_step": 2.0,
            "vga_supported": True,
            "amp_supported": False,
        }

    async def set_gain_profile(
        self,
        lna_db: float | None = None,
        vga_db: float | None = None,
        amp: bool | None = None,
    ) -> bool:
        lna_values = tuple(self._limits.get("lna_db", (0, 0, 16, 33)))
        if lna_db is not None:
            try:
                target = float(lna_db)
            except (TypeError, ValueError):
                return False
            if not math.isfinite(target):
                return False
            codes = [i for i in range(len(lna_values)) if i != 1] or [0]
            self._lna_code = min(
                codes, key=lambda i: abs(float(lna_values[i]) - target)
            )
        if vga_db is not None:
            try:
                target = float(vga_db)
            except (TypeError, ValueError):
                return False
            if not math.isfinite(target):
                return False
            vga_max = int(self._limits.get("vga_max_code", 31))
            code = int(round(max(0.0, min(vga_max * 2.0, target)) / 2.0))
            self._vga_code = max(0, min(vga_max, code))
        total = float(lna_values[int(self._lna_code)]) + float(self._vga_code) * 2.0
        self._gain_db = total
        self.info.gain_db = round(total, 1)
        if self._opened and self._handle:
            try:
                await asyncio.to_thread(self._apply_gain_sync, self._gain_db)
            except Exception as exc:  # noqa: BLE001
                log.warning("Fobos gain profile apply failed: %s", exc)
                return False
        self._reset_spectrum_filters()
        return True

    def _read_info_values(self) -> None:
        self._hw_revision = self._read_info(_INFO_HW_REVISION) or "3.0.0"
        self._fw_version = self._read_info(_INFO_FW_VERSION)
        self._fw_build = self._read_info(_INFO_FW_BUILD)
        self._hw_major = _parse_hw_major(self._hw_revision)
        limits = _LIMITS.get(self._hw_major)
        if limits is None:
            log.warning(
                "Fobos SDR hw revision %s is not known; using rev 3 limits",
                self._hw_revision,
            )
            limits = _LIMITS[3]
        self._limits = limits

    def _open_sync(self) -> None:
        lib, lib_path = _load_libusb()
        self._lib = lib
        self._lib_path = lib_path
        ctx = C.c_void_p()
        rc = lib.libusb_init(C.byref(ctx))
        if rc != 0:
            raise RuntimeError(f"libusb init failed: {_usb_error(lib, rc)}")
        handle = C.c_void_p()
        chosen_desc: _DeviceDescriptor | None = None
        chosen_speed = 0
        found = False
        stock = False
        serial_seen = ""
        try:
            lst = C.POINTER(C.c_void_p)()
            count = lib.libusb_get_device_list(ctx, C.byref(lst))
            if count <= 0:
                raise RuntimeError("No Fobos SDR device found")
            try:
                for i in range(int(count)):
                    desc = _DeviceDescriptor()
                    if lib.libusb_get_device_descriptor(lst[i], C.byref(desc)) != 0:
                        continue
                    if (desc.idVendor, desc.idProduct) != (FOBOS_VENDOR, FOBOS_PRODUCT):
                        continue
                    found = True
                    if int(desc.bcdDevice) != FOBOS_BCD_AGILE:
                        stock = True
                        continue
                    if self._serial:
                        h = C.c_void_p()
                        if lib.libusb_open(lst[i], C.byref(h)) != 0:
                            continue
                        serial = _read_string(lib, h, desc.iSerialNumber)
                        lib.libusb_close(h)
                        if serial and serial.lower() != self._serial.lower():
                            continue
                    rc = lib.libusb_open(lst[i], C.byref(handle))
                    if rc != 0:
                        raise RuntimeError(f"Fobos open failed: {_usb_error(lib, rc)}")
                    chosen_desc = desc
                    try:
                        chosen_speed = int(lib.libusb_get_device_speed(lst[i]))
                    except Exception:  # noqa: BLE001
                        chosen_speed = 0
                    break
            finally:
                lib.libusb_free_device_list(lst, 1)
            if not handle:
                if stock:
                    raise RuntimeError(
                        "Fobos SDR runs the stock firmware; the agile firmware "
                        "(v3.0+) is required"
                    )
                if not found:
                    raise RuntimeError("No Fobos SDR device found")
                if self._serial:
                    raise RuntimeError(f"Fobos SDR with serial {self._serial!r} not found")
                raise RuntimeError("Fobos SDR could not be opened (busy or no permission)")
            rc = lib.libusb_claim_interface(handle, 0)
            if rc != 0:
                raise RuntimeError(f"Fobos claim interface failed: {_usb_error(lib, rc)}")
            self._ctx = ctx
            self._handle = handle
            if chosen_desc is not None:
                serial_seen = _read_string(lib, handle, chosen_desc.iSerialNumber)
                self._manufacturer = _read_string(
                    lib, handle, chosen_desc.iManufacturer
                ) or self._manufacturer
                self._product = _read_string(
                    lib, handle, chosen_desc.iProduct
                ) or self._product
            self._read_info_values()
            self._usb_speed = int(chosen_speed)
            bcd_usb = int(chosen_desc.bcdUSB) if chosen_desc is not None else 0
            if usb_link_is_usb2(self._usb_speed, bcd_usb):
                self._limits = limits_for_usb_link(
                    self._limits, self._usb_speed, bcd_usb
                )
                self._usb2_limited = True
                log.info(
                    "Fobos SDR on USB 2 link (speed=%s, bcdUSB=0x%04x): "
                    "limiting IQ sample rate to %.1f MS/s",
                    self._usb_speed, bcd_usb, self._limits["max_rate"] / 1e6,
                )
            if serial_seen:
                self._serial = serial_seen
            self.info.id = f"fobos-{self._serial}" if self._serial else self.info.id
            self.info.name = (
                f"Fobos SDR {self._serial}" if self._serial else "Fobos SDR"
            )
            self.info.driver = "fobos"
            self.info.tuner = "Fobos SDR"
            self.info.min_freq = int(self._limits["min_freq"])
            self.info.max_freq = int(self._limits["max_freq"])
            self.info.max_sample_rate = int(self._limits["max_rate"])
            self.max_sample_rate = int(self._limits["max_rate"])

            rate = self.normalize_sample_rate(self.sample_rate)
            self._apply_rate_metadata(rate)
            freq = int(self._freq or 100_000_000)
            self._send_cmd(_CMD_OPEN, 0)
            if self._baseband_filter_hz is None:
                self._send_u64(_CMD_SET_AUTO_BANDWIDTH, int(0.9 * 1024))
            self._send_u64(_CMD_SET_SAMPLE_RATE, rate)
            if self._baseband_filter_hz is not None:
                self._send_u64(_CMD_SET_BANDWIDTH, int(self._baseband_filter_hz))
            self._send_u64(_CMD_SET_FREQUENCY, freq)
            self._apply_gain_sync(self._gain_db)
            self._freq = freq
            self.info.gain_db = (
                round(float(self._gain_db), 1) if self._gain_db is not None else None
            )
            self._opened = True
            self.info.connected = True
            log.info(
                "connected to Fobos SDR: %s (hw %s, fw %s, serial %s, %.3f MS/s)",
                self.info.name,
                self._hw_revision,
                " ".join(x for x in (self._fw_version, self._fw_build) if x),
                self._serial,
                rate / 1e6,
            )
        except BaseException:
            with contextlib.suppress(Exception):
                if self._handle:
                    lib.libusb_release_interface(self._handle, 0)
                if handle:
                    lib.libusb_close(handle)
            with contextlib.suppress(Exception):
                lib.libusb_exit(ctx)
            self._ctx = None
            self._handle = None
            self._lib = None
            self._lib_path = ""
            raise

    # -- streaming -------------------------------------------------------
    def _notify_stream(self) -> None:
        ev, loop = self._stream_event, self._stream_loop
        if ev is not None and loop is not None:
            with contextlib.suppress(RuntimeError):
                loop.call_soon_threadsafe(ev.set)

    def _set_stream_failure(self, message: str) -> None:
        self._stream_fail = message
        self._notify_stream()

    def _on_async_transfer(self, tptr, generation: int) -> None:
        if not tptr:
            return
        lib = self._lib
        if lib is None:
            return
        try:
            t = C.cast(tptr, C.POINTER(_UsbTransfer)).contents
            status = int(t.status)
            actual = int(t.actual_length)
            # user_data stores index+1: ctypes returns None for a NULL
            # c_void_p, so index 0 must not be encoded as 0.
            idx = int(t.user_data) - 1 if t.user_data is not None else -1
        except Exception:  # noqa: BLE001
            return
        notify = False
        fail: str | None = None
        with self._async_lock:
            if 0 <= idx < len(self._async_inflight) and self._async_inflight[idx]:
                self._async_inflight[idx] = False
                self._async_active = max(0, self._async_active - 1)
            abort = (
                self._async_abort
                or self._reader_stop.is_set()
                or generation != self._reader_generation
            )
            if not abort:
                if status == 0:
                    if idx >= 0:
                        self._async_ready.append((idx, actual))
                        self._async_ready_bytes += max(0, actual)
                        if self._async_ready_bytes >= self._chunk_bytes:
                            notify = True
                elif status != 3:  # CANCELLED is expected on stop
                    names = {
                        1: "error", 2: "timed out", 4: "stall",
                        5: "no device", 6: "overflow",
                    }
                    self._async_abort = True
                    fail = f"Fobos stream failed: {names.get(status, f'transfer status {status}')}"
        if fail:
            self._set_stream_failure(fail)
        if notify:
            self._notify_stream()

    def _reader_loop_async(self, generation: int) -> None:
        lib, ctx = self._lib, self._ctx
        if lib is None or ctx is None:
            return
        tv = _Timeval(0, 10_000)
        while True:
            with self._async_lock:
                active = self._async_active
                abort = self._async_abort
            if active <= 0 and (abort or self._reader_stop.is_set()):
                break
            try:
                lib.libusb_handle_events_timeout_completed(ctx, C.byref(tv), None)
            except Exception:  # noqa: BLE001
                break

    def _free_async_transfers(self) -> None:
        lib = self._lib
        transfers = self._async_transfers or []
        if lib is not None:
            for tptr in transfers:
                with contextlib.suppress(Exception):
                    lib.libusb_free_transfer(tptr)
        self._async_transfers = []
        self._async_buffers = []
        self._async_cb = None
        with self._async_lock:
            self._async_active = 0
            self._async_abort = True
            self._async_inflight = []
            self._async_ready.clear()
            self._async_ready_bytes = 0

    def _start_reader(self) -> None:
        lib, _ = _load_libusb()
        if self._handle is None:
            raise RuntimeError("Fobos device is not open")
        stop = self._reader_stop
        stop.clear()
        self._reader_generation += 1
        gen = self._reader_generation
        with self._stream_lock:
            self._stream_buf.clear()
        transfer_samples = int(getattr(self, "_transfer_samples", _USB_TRANSFER_SAMPLES))
        transfer_bytes = transfer_samples * 4
        count = _ASYNC_TRANSFER_COUNT

        def on_done(ptr, generation=gen):
            self._on_async_transfer(ptr, generation)

        callback = _UsbCallbackType(on_done)
        self._async_cb = callback
        transfers: list = []
        buffers: list = []
        try:
            for index in range(count):
                buf = C.create_string_buffer(transfer_bytes)
                tptr = lib.libusb_alloc_transfer(0)
                if not tptr:
                    raise RuntimeError("libusb_alloc_transfer failed")
                t = C.cast(tptr, C.POINTER(_UsbTransfer)).contents
                t.dev_handle = self._handle.value if hasattr(self._handle, "value") else self._handle
                t.flags = 0
                t.endpoint = _EP_BULK_IN
                t.type = 2  # LIBUSB_TRANSFER_TYPE_BULK
                t.timeout = 0
                t.status = 0
                t.length = transfer_bytes
                t.actual_length = 0
                t.callback = C.cast(callback, C.c_void_p).value
                t.user_data = index + 1
                t.buffer = C.addressof(buf)
                t.num_iso_packets = 0
                transfers.append(tptr)
                buffers.append(buf)
        except Exception:
            if lib is not None:
                for tptr in transfers:
                    lib.libusb_free_transfer(tptr)
            self._async_cb = None
            raise
        self._async_transfers = transfers
        self._async_buffers = buffers
        with self._async_lock:
            self._async_abort = False
            self._async_active = 0
            self._async_inflight = [False] * count
            self._async_ready.clear()
            self._async_ready_bytes = 0
        try:
            self._send_cmd(_CMD_START, transfer_samples // _PACK_SAMPLES)
            failed: str | None = None
            with self._async_lock:
                for index, tptr in enumerate(transfers):
                    rc = lib.libusb_submit_transfer(tptr)
                    if rc != 0:
                        failed = _usb_error(lib, rc)
                        self._async_abort = True
                        break
                    self._async_inflight[index] = True
                    self._async_active += 1
            if failed is not None:
                raise RuntimeError(f"Fobos submit failed: {failed}")
        except Exception:
            with self._async_lock:
                self._async_abort = True
                to_cancel = list(self._async_transfers)
            for tptr in to_cancel:
                with contextlib.suppress(Exception):
                    lib.libusb_cancel_transfer(tptr)
            tv = _Timeval(0, 10_000)
            for _ in range(100):
                with self._async_lock:
                    active = self._async_active
                if active <= 0:
                    break
                with contextlib.suppress(Exception):
                    lib.libusb_handle_events_timeout_completed(self._ctx, C.byref(tv), None)
            self._free_async_transfers()
            raise
        self._reader_thread = threading.Thread(
            target=self._reader_loop_async, args=(gen,), name="fobos-usb", daemon=True
        )
        self._reader_thread.start()

    def _stop_reader(self) -> None:
        self._reader_generation += 1
        self._reader_stop.set()
        lib = self._lib
        with self._async_lock:
            self._async_abort = True
            to_cancel = [
                self._async_transfers[i]
                for i, flag in enumerate(self._async_inflight)
                if flag and i < len(self._async_transfers)
            ]
        if lib is not None:
            for tptr in to_cancel:
                with contextlib.suppress(Exception):
                    lib.libusb_cancel_transfer(tptr)
        self._notify_stream()
        thread, self._reader_thread = self._reader_thread, None
        if thread is not None and thread is not threading.current_thread():
            thread.join(timeout=2.0)
        if thread is None or not thread.is_alive():
            self._free_async_transfers()
        with self._stream_lock:
            self._stream_buf.clear()

    def _release_items(self, items: list[tuple[int, int]]) -> None:
        lib = self._lib
        if lib is None:
            return
        error: str | None = None
        with self._async_lock:
            if self._reader_stop.is_set() or self._async_abort:
                return
            for idx, _length in items:
                if not (0 <= idx < len(self._async_transfers)):
                    continue
                if idx < len(self._async_inflight) and self._async_inflight[idx]:
                    continue
                rc = lib.libusb_submit_transfer(self._async_transfers[idx])
                if rc != 0:
                    error = _usb_error(lib, rc)
                    self._async_abort = True
                    break
                if idx < len(self._async_inflight):
                    self._async_inflight[idx] = True
                self._async_active += 1
        if error:
            self._set_stream_failure(f"Fobos resubmit failed: {error}")

    def _close_sync(self) -> None:
        lib, handle, ctx = self._lib, self._handle, self._ctx
        self._stop_reader()
        if lib is not None and handle:
            with contextlib.suppress(Exception):
                self._send_cmd(_CMD_STOP, 0, ignore_errors=True)
            with contextlib.suppress(Exception):
                self._send_cmd(_CMD_CLOSE, 0, ignore_errors=True)
            with contextlib.suppress(Exception):
                lib.libusb_release_interface(handle, 0)
            with contextlib.suppress(Exception):
                lib.libusb_close(handle)
        if lib is not None and ctx is not None:
            with contextlib.suppress(Exception):
                lib.libusb_exit(ctx)
        self._handle = None
        self._ctx = None
        self._lib = None
        self._lib_path = ""
        self._opened = False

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
            await asyncio.to_thread(self._start_reader)
        except Exception:
            await asyncio.to_thread(self._close_sync)
            self.info.connected = False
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
        self._freq = 0
        self._offset_hz = 0.0
        self._mix_phase = 0.0
        self._reset_iq_state()
        self._reset_spectrum_filters()
        self._closing = False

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

    async def _take_chunk_items(self) -> list[tuple[int, int]]:
        need = self._chunk_bytes
        while True:
            if self._stream_fail:
                raise ConnectionError(self._stream_fail)
            if not self._handle or not self._opened:
                raise ConnectionError("Fobos device is not open")
            ev = self._stream_event
            items: list[tuple[int, int]] | None = None
            with self._async_lock:
                if self._async_ready_bytes >= need and self._async_ready:
                    items = []
                    got = 0
                    while got < need and self._async_ready:
                        idx, length = self._async_ready.popleft()
                        items.append((idx, length))
                        got += length
                    self._async_ready_bytes = max(0, self._async_ready_bytes - got)
                elif ev is not None:
                    ev.clear()
            if items is not None:
                await asyncio.sleep(0)
                return items
            if ev is None:
                raise ConnectionError("Fobos stream unavailable")
            try:
                await asyncio.wait_for(ev.wait(), timeout=1.0)
            except asyncio.TimeoutError as exc:
                if self._stream_fail:
                    raise ConnectionError(self._stream_fail) from exc
                raise ConnectionError("Fobos stream timeout") from exc

    async def _take_raw_chunk(self) -> bytes:
        """Compatibility helper: return one chunk as copied raw bytes."""
        items = await self._take_chunk_items()
        try:
            parts = []
            for idx, length in items:
                buf = self._async_buffers[idx]
                parts.append(C.string_at(C.addressof(buf), max(0, length)))
            return b"".join(parts)
        finally:
            self._release_items(items)

    def set_spectrum_fps(self, fps) -> bool:
        """Pace Fobos waterfall rows by wall time when a fixed FPS is chosen."""
        text = str(fps if fps is not None else "").strip().lower()
        if text in ("", "auto", "0", "none", "off"):
            self._spectrum_emit_every = 5
            self._spectrum_min_interval = 0.0
            self._spectrum_chunk_index = 0
            return True
        if not super().set_spectrum_fps(text):
            return False
        self._spectrum_emit_every = 1
        self._spectrum_chunk_index = 0
        return True

    def set_iq_recording_enabled(self, enabled: bool) -> None:
        self.want_iq_cu8 = bool(enabled)

    def set_wideband_iq_enabled(self, enabled: bool) -> None:
        """Let the wideband scanner reuse this receiver's complex IQ blocks."""
        self._wideband_iq = bool(enabled)

    def _convert_raw_chunk(self, raw: bytes, dc_remove: bool = True) -> np.ndarray:
        """Hot-path raw conversion reusing scratch buffers (no per-block allocs)."""
        words = np.frombuffer(raw, dtype="<u2")
        sample_words = (words.size // 2) * 2
        if sample_words <= 0:
            return np.zeros(0, dtype=np.complex64)
        pairs = words[:sample_words].reshape(-1, 2)
        first = int(pairs[0, 0] & pairs[0, 1] & (_USB_FLAG_IQ | _USB_FLAG_ORDER))
        if first & _USB_FLAG_ORDER:
            return _convert_raw_iq(raw, dc_remove=dc_remove)
        i_word = 0 if (first & _USB_FLAG_IQ) else 1
        n = len(pairs)
        if len(self._conv_f) < n:
            self._conv_f = np.empty((n, 2), dtype=np.float32)
            self._conv_words = np.empty((n, 2), dtype=np.uint16)
        v = self._conv_words[:n]
        f = self._conv_f[:n]
        np.bitwise_and(pairs, np.uint16(_USB_WORD_MASK), out=v)
        if i_word:
            # Stream Q first, so feed the reversed columns straight into the
            # contiguous [I, Q] scratch layout.
            np.copyto(f, v[:, ::-1], casting="unsafe")
        else:
            np.copyto(f, v, casting="unsafe")
        f -= np.float32(_ADC_MIDSCALE)
        f *= np.float32(1.0 / _ADC_MIDSCALE)
        if dc_remove:
            f[:, 0] -= f[:, 0].mean()
            f[:, 1] -= f[:, 1].mean()
        return f.view(np.complex64).ravel()

    def _convert_chunk_items(
        self, items: list[tuple[int, int]], dc_remove: bool = True
    ) -> np.ndarray:
        """Convert pooled USB buffers to centred, unnormalised (+-8192) IQ.

        Only mask + float cast + one subtract pass; the 1/8192 normalisation
        is deferred to the tiny decimated block (see RtltcpDevice).
        """
        total_bytes = 0
        first_words = None
        for idx, length in items:
            usable = (max(0, int(length)) // 4) * 4
            total_bytes += usable
            if first_words is None and usable >= 4:
                buf = self._async_buffers[idx]
                first_words = np.frombuffer(buf, dtype="<u2", count=4).reshape(-1, 2)
        if total_bytes <= 0 or first_words is None:
            return np.zeros(0, dtype=np.complex64)
        first = int(first_words[0, 0] & first_words[0, 1] & (_USB_FLAG_IQ | _USB_FLAG_ORDER))
        i_word = 0 if (first & _USB_FLAG_IQ) else 1
        second_first = bool(first & _USB_FLAG_ORDER)
        # Estimate the front-end DC offset from a strided subset of the raw
        # codes (cheap) so conversion still needs only one subtraction pass.
        sum_i = 0.0
        sum_q = 0.0
        count_dc = 0
        mask_u16 = np.uint16(_USB_WORD_MASK)
        for idx, length in items:
            usable = (max(0, int(length)) // 4) * 4
            if usable <= 0:
                continue
            buf = self._async_buffers[idx]
            words = np.frombuffer(buf, dtype="<u2", count=usable // 2)
            pairs = words.reshape(-1, 2)
            sub = pairs[::64]
            if len(sub) == 0:
                continue
            if i_word:
                si = sub[:, 1] & mask_u16
                sq = sub[:, 0] & mask_u16
            else:
                si = sub[:, 0] & mask_u16
                sq = sub[:, 1] & mask_u16
            sum_i += float(np.sum(si, dtype=np.float64))
            sum_q += float(np.sum(sq, dtype=np.float64))
            count_dc += len(sub)
        if dc_remove and count_dc > 0:
            mean_i = sum_i / count_dc
            mean_q = sum_q / count_dc
        else:
            mean_i = mean_q = float(_ADC_MIDSCALE)
        n_total = total_bytes // 4
        if len(self._conv_f) < n_total:
            self._conv_f = np.empty((n_total, 2), dtype=np.float32)
            self._conv_words = np.empty((n_total, 2), dtype=np.uint16)
        offset = 0
        for idx, length in items:
            usable = (max(0, int(length)) // 4) * 4
            if usable <= 0:
                continue
            buf = self._async_buffers[idx]
            words = np.frombuffer(buf, dtype="<u2", count=usable // 2)
            pairs = words.reshape(-1, 2)
            count = len(pairs)
            if count <= 0:
                continue
            v = self._conv_words[offset:offset + count]
            f = self._conv_f[offset:offset + count]
            np.bitwise_and(pairs, mask_u16, out=v)
            if second_first and count % (2 * _PACK_SAMPLES) == 0:
                # Every adjacent pair of packs arrives swapped; rearrange the
                # cast into the contiguous [I, Q] layout with strided copies
                # (same cost as a plain contiguous copy for pack-sized chunks).
                vv = v.reshape(-1, 2, _PACK_SAMPLES, 2)
                ff = f.reshape(-1, 2, _PACK_SAMPLES, 2)
                if i_word:
                    np.copyto(ff, vv[:, ::-1, :, ::-1], casting="unsafe")
                else:
                    np.copyto(ff, vv[:, ::-1], casting="unsafe")
            elif i_word:
                np.copyto(f, v[:, ::-1], casting="unsafe")
            else:
                np.copyto(f, v, casting="unsafe")
            offset += count
        f = self._conv_f[:offset]
        if len(f):
            # Separate column subtracts are ~4x faster than broadcasting a
            # 2-element vector over the interleaved array in numpy.
            f[:, 0] -= np.float32(mean_i)
            f[:, 1] -= np.float32(mean_q)
        return f.view(np.complex64).ravel()

    async def read(self):
        lock = self._read_lock
        if lock is None:
            lock = asyncio.Lock()
        async with lock:
            items = await self._take_chunk_items()

            def _process():
                iq = self._convert_chunk_items(items)
                if not len(iq):
                    return None
                cu8 = (
                    _iq_to_cu8(iq * np.float32(1.0 / _ADC_MIDSCALE))
                    if self.want_iq_cu8 else None
                )
                # Wideband mode: the main receiver only computes the shared
                # panorama; the scanner's virtual channels demodulate this
                # same raw IQ block.  Copy it out of the reusable conversion
                # scratch buffer before the next USB transfer overwrites it.
                raw_iq = iq.copy() if self._wideband_iq else None
                chunk = self._demod_iq(iq)
                chunk.iq_cu8 = cu8
                if raw_iq is not None:
                    chunk.raw_iq = raw_iq
                    chunk.raw_iq_scale = float(
                        getattr(self, "_input_iq_scale", 1.0) or 1.0
                    )
                return chunk

            try:
                chunk = await run_dsp_thread(_process)
            finally:
                # Return the transfer buffers to USB on the event-loop thread
                # once the worker copied/converted them.
                self._release_items(items)
            if chunk is None:
                raise ConnectionError("Fobos stream empty")
            return chunk

    async def skip(self) -> None:
        lock = self._read_lock
        if lock is None:
            lock = asyncio.Lock()
        async with lock:
            items = await self._take_chunk_items()
            self._release_items(items)

    async def drain(self, quiet: float = 0.02, budget: float = 0.08) -> int:
        lock = self._read_lock
        if lock is None:
            lock = asyncio.Lock()
        async with lock:
            discarded = 0
            with self._async_lock:
                items = list(self._async_ready)
                self._async_ready.clear()
                discarded = self._async_ready_bytes
                self._async_ready_bytes = 0
            self._release_items(items)
            self._reset_iq_state()
            if self._stream_event is not None:
                self._stream_event.clear()
            return discarded

    # -- controls --------------------------------------------------------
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
            await self._set_frequency_with_retry(new_freq)

    async def _set_frequency_with_retry(self, freq: int) -> None:
        """Send SET_FREQUENCY, retrying transient libusb I/O / busy errors.

        The first control transfer right after streaming starts can fail
        transiently with LIBUSB_ERROR_IO on real Fobos SDR hardware.
        """
        for attempt in range(8):
            try:
                await asyncio.to_thread(self._send_u64, _CMD_SET_FREQUENCY, freq)
                return
            except RuntimeError as exc:
                message = str(exc)
                transient = (
                    "LIBUSB_ERROR_IO" in message or "LIBUSB_ERROR_BUSY" in message
                )
                if attempt < 7 and transient:
                    await asyncio.sleep(0.04)
                    continue
                raise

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
        self._lna_code, self._vga_code = self._gain_codes(self._gain_db)
        self.info.gain_db = round(self._gain_db, 1) if self._gain_db is not None else None
        if self._opened and self._handle:
            await asyncio.to_thread(self._apply_gain_sync, self._gain_db)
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

        def reconfigure() -> None:
            self._stop_reader()
            self._send_cmd(_CMD_STOP, 0, ignore_errors=True)
            self._apply_rate_metadata(target)
            self._reset_iq_state()
            self._reset_spectrum_filters()
            self._filter_cache.clear()
            self._send_u64(_CMD_SET_SAMPLE_RATE, target)
            if self._baseband_filter_hz is not None:
                self._send_u64(_CMD_SET_BANDWIDTH, int(self._baseband_filter_hz))
            self._start_reader()

        try:
            # Serialise with read(): stopping/freeing transfers while the
            # pump is consuming/resubmitting them crashes or hangs libusb.
            lock = self._read_lock
            if lock is not None:
                async with lock:
                    await asyncio.to_thread(reconfigure)
            else:
                await asyncio.to_thread(reconfigure)
        except Exception as exc:  # noqa: BLE001
            log.warning("Fobos cannot set sample rate %s: %s", target, exc)
            self._stream_fail = f"Fobos reconfiguration failed: {exc}"
            self._notify_stream()
            return False
        return True
