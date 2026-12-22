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
from pathlib import Path

import numpy as np

from .. import config
from ..models import SdrInfo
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
_USB_TRANSFER_SAMPLES = 65536           # 256 KiB per bulk transfer, multiple of 8192
_MAX_BUFFER_SECONDS = 1.0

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
        found = ctypes.util.find_library("usb-1.0")
        if found:
            out.append(found)
        out += [
            "libusb-1.0.so.0",
            "/usr/lib/x86_64-linux-gnu/libusb-1.0.so.0",
            "/usr/lib/aarch64-linux-gnu/libusb-1.0.so.0",
            "/usr/lib/libusb-1.0.so.0",
            "/usr/local/lib/libusb-1.0.so.0",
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
    words = np.frombuffer(raw, dtype="<u2").reshape(-1, 2)
    if not len(words):
        return np.zeros(0, dtype=np.complex64)
    first = int(words[0, 0] & words[0, 1] & (_USB_FLAG_IQ | _USB_FLAG_ORDER))
    i_word = 0 if (first & _USB_FLAG_IQ) else 1
    second_first = bool(first & _USB_FLAG_ORDER)
    packs = words.reshape(-1, _PACK_SAMPLES, 2)
    if second_first and len(packs) >= 2:
        pairs = len(packs) // 2
        packed = packs[: pairs * 2].reshape(pairs, 2, _PACK_SAMPLES, 2)
        packs = packed[:, ::-1].reshape(-1, _PACK_SAMPLES, 2)
    ni = (packs[:, :, i_word] & _USB_WORD_MASK).astype(np.float32)
    nq = (packs[:, :, i_word ^ 1] & _USB_WORD_MASK).astype(np.float32)
    i = (ni - _ADC_MIDSCALE) * (1.0 / _ADC_MIDSCALE)
    q = (nq - _ADC_MIDSCALE) * (1.0 / _ADC_MIDSCALE)
    if dc_remove:
        # Remove the residual DC offset of the zero-IF front-end.  This is
        # the same DC-blocking purpose as libfobos' software DC filter; it
        # keeps the centre spike from hiding weak signals near the LO.
        i -= float(np.mean(i))
        q -= float(np.mean(q))
    return (i + 1j * q).reshape(-1).astype(np.complex64, copy=False)


def _iq_to_cu8(iq: np.ndarray) -> bytes:
    if not len(iq):
        return b""
    scale = 127.5
    ui = np.clip(iq.real * scale + 127.5, 0.0, 255.0).astype(np.uint8)
    uq = np.clip(iq.imag * scale + 127.5, 0.0, 255.0).astype(np.uint8)
    raw = np.empty(len(iq) * 2, dtype=np.uint8)
    raw[0::2] = ui
    raw[1::2] = uq
    return raw.tobytes()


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
        self.min_sample_rate = 8_000_000
        self.max_sample_rate = 50_000_000
        self._gain_db = float(gain) if gain is not None else None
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
        self._stream_fail: str | None = None
        self._closing = False
        self._opened = False
        self._io_lock = threading.Lock()
        self._chunk_samples = 8192
        self._chunk_bytes = self._chunk_samples * 4
        self._set_rate_sizes(rate)

    # -- geometry / rate helpers ----------------------------------------
    def _set_rate_sizes(self, rate: int) -> None:
        rate = max(8_000_000, int(rate))
        # ~68 ms of IQ per AudioChunk, aligned to the 8192-sample USB block.
        samples = max(
            8192,
            int(round((rate * 0.068) / 8192.0)) * 8192,
        )
        # Bound per-chunk work for 25..64 MS/s; shorter chunks keep the
        # frame rate responsive instead of building multi-megabyte blocks.
        samples = min(samples, 540_672)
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
        rates = tuple(self._limits.get("rates") or ())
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
            # Sensible starting point: mid VGA, low-noise LNA.
            return 0, 16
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

    def _apply_gain_sync(self, db: float | None) -> bool:
        code, vga = self._gain_codes(db)
        self._send_cmd(_CMD_SET_LNA, code, ignore_errors=True)
        self._send_cmd(_CMD_SET_VGA, vga, ignore_errors=True)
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
            self._send_u64(_CMD_SET_AUTO_BANDWIDTH, int(0.9 * 1024))
            self._send_u64(_CMD_SET_SAMPLE_RATE, rate)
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

    def _reader_loop(self, generation: int) -> None:
        lib, handle = self._lib, self._handle
        if lib is None or not handle:
            return
        transfer_samples = _USB_TRANSFER_SAMPLES
        transfer_bytes = transfer_samples * 4
        buf = C.create_string_buffer(transfer_bytes)
        actual = C.c_int(0)
        stop = self._reader_stop
        max_buffer = int(
            max(
                2 * self._chunk_bytes,
                min(64 * 1024 * 1024, int(self.sample_rate * 4 * 0.25)),
            )
        )
        drop_unit = _PACK_UNIT * 4
        while not stop.is_set() and generation == self._reader_generation:
            actual.value = 0
            rc = lib.libusb_bulk_transfer(
                handle, _EP_BULK_IN, buf, transfer_bytes, C.byref(actual),
                _BULK_TIMEOUT_MS,
            )
            if generation != self._reader_generation or stop.is_set():
                break
            if rc == -7:  # LIBUSB_ERROR_TIMEOUT
                continue
            if rc != 0:
                self._set_stream_failure(f"Fobos stream failed: {_usb_error(lib, rc)}")
                break
            if actual.value != transfer_bytes:
                if actual.value == 0:
                    continue
                # A short transfer drops samples; keep streaming, the DSP
                # tolerates a small continuity gap in the waterfall.
                if actual.value <= 0:
                    continue
            data = buf.raw[: actual.value]
            with self._stream_lock:
                if len(self._stream_buf) + len(data) > max_buffer:
                    drop = len(self._stream_buf) + len(data) - max_buffer
                    drop = ((drop + drop_unit - 1) // drop_unit) * drop_unit
                    if drop > 0:
                        del self._stream_buf[:drop]
                self._stream_buf.extend(data)
            self._notify_stream()

    def _start_reader(self) -> None:
        stop = self._reader_stop
        stop.clear()
        self._reader_generation += 1
        gen = self._reader_generation
        with self._stream_lock:
            self._stream_buf.clear()
        self._send_cmd(_CMD_START, _USB_TRANSFER_SAMPLES // _PACK_SAMPLES)
        self._reader_thread = threading.Thread(
            target=self._reader_loop, args=(gen,), name="fobos-usb", daemon=True
        )
        self._reader_thread.start()

    def _stop_reader(self) -> None:
        self._reader_generation += 1
        self._reader_stop.set()
        self._notify_stream()
        thread, self._reader_thread = self._reader_thread, None
        if thread is not None and thread is not threading.current_thread():
            thread.join(timeout=1.5)
        with self._stream_lock:
            self._stream_buf.clear()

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
        self._freq = 0
        self._offset_hz = 0.0
        self._mix_phase = 0.0
        self._reset_iq_state()
        self._reset_spectrum_filters()
        self._closing = False

    def _reset_iq_state(self) -> None:
        self._iq_tail = np.zeros(0, dtype=np.complex64)
        self._decim_tail = np.zeros(0, dtype=np.complex64)
        self._mix_phase = 0.0

    async def _take_raw_chunk(self) -> bytes:
        need = self._chunk_bytes
        while True:
            if self._stream_fail:
                raise ConnectionError(self._stream_fail)
            if not self._handle or not self._opened:
                raise ConnectionError("Fobos device is not open")
            ev = self._stream_event
            data: bytes | None = None
            with self._stream_lock:
                if len(self._stream_buf) >= need:
                    data = bytes(self._stream_buf[:need])
                    del self._stream_buf[:need]
                elif ev is not None:
                    ev.clear()
            if data is not None:
                # Yield to the event loop even when the producer already
                # buffered another chunk: pump/read callers may otherwise
                # stay CPU-bound without ever yielding between blocks.
                await asyncio.sleep(0)
                return data
            if ev is None:
                raise ConnectionError("Fobos stream unavailable")
            try:
                await asyncio.wait_for(ev.wait(), timeout=1.0)
            except asyncio.TimeoutError as exc:
                if self._stream_fail:
                    raise ConnectionError(self._stream_fail) from exc
                raise ConnectionError("Fobos stream timeout") from exc

    async def read(self):
        raw = await self._take_raw_chunk()
        # Rate changes can race with a chunk already being assembled.
        while len(raw) != self._chunk_bytes and not self._closing:
            raw = await self._take_raw_chunk()
        iq = _convert_raw_iq(raw)
        if not len(iq):
            raise ConnectionError("Fobos stream empty")
        cu8 = _iq_to_cu8(iq)
        chunk = self._demod_iq(iq)
        chunk.iq_cu8 = cu8
        return chunk

    async def skip(self) -> None:
        raw = await self._take_raw_chunk()
        while len(raw) != self._chunk_bytes and not self._closing:
            raw = await self._take_raw_chunk()

    async def drain(self, quiet: float = 0.02, budget: float = 0.08) -> int:
        with self._stream_lock:
            discarded = len(self._stream_buf)
            self._stream_buf.clear()
        self._reset_iq_state()
        if self._stream_event is not None:
            self._stream_event.clear()
        return discarded

    # -- controls --------------------------------------------------------
    async def tune(self, freq: int, mode: str) -> None:
        if mode != self._mode:
            self._deemph = 0.0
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
            await asyncio.to_thread(self._send_u64, _CMD_SET_FREQUENCY, new_freq)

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
            self._start_reader()

        try:
            await asyncio.to_thread(reconfigure)
        except Exception as exc:  # noqa: BLE001
            log.warning("Fobos cannot set sample rate %s: %s", target, exc)
            self._stream_fail = f"Fobos reconfiguration failed: {exc}"
            self._notify_stream()
            return False
        return True
