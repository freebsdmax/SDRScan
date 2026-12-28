# SPDX-License-Identifier: GPL-3.0-or-later
"""Direct RTL-SDR backend through librtlsdr (no rtl_tcp helper process).

The Windows distribution already bundles the Osmocom ``librtlsdr.dll`` (and
its libusb/libwinpthread dependencies); Linux uses ``librtlsdr.so`` when
installed.  This backend talks to that library with ctypes, streams raw cu8
IQ from librtlsdr's async callback into the same ``RtltcpDevice`` DSP pipeline
and therefore avoids the single-client Windows ``rtl_tcp.exe`` helper that
could remain stuck after a stream error.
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
from .base import AudioChunk, parse_option_bool, parse_option_int, run_dsp_thread
from .rtltcp import RtltcpDevice, parse_cu8_iq

log = logging.getLogger(__name__)

RTL_MAX_RATE = 3_200_000
RTL_MIN_RATE = 240_000
RTL_MIN_FREQ = 24_000_000
RTL_MAX_FREQ = 1_766_000_000

_TUNER_NAMES = {
    0: "Unknown",
    1: "E4000",
    2: "FC0012",
    3: "FC0013",
    4: "FC2580",
    5: "R820T",
    6: "R828D",
}

_LIB_LOCK = threading.Lock()
_LIB: C.CDLL | None = None
_LIB_PATH: str = ""
_LIB_FAILED = False
_DLL_DIRS: list[object] = []

_READ_CB = C.CFUNCTYPE(None, C.POINTER(C.c_uint8), C.c_uint32, C.c_void_p)


def _candidate_libraries() -> list[Path]:
    env = os.environ.get("SDRSCAN_RTL_DLL", "").strip()
    out: list[Path] = []
    if env:
        out.append(Path(env))
    if os.name == "nt":
        names = ("librtlsdr.dll", "rtlsdr.dll")
    else:
        names = ("librtlsdr.so.2", "librtlsdr.so", "librtlsdr.so.0")

    dirs: list[Path] = []
    for raw in (
        getattr(sys, "executable", ""),
        sys.argv[0] if sys.argv else "",
        os.getcwd(),
    ):
        if not raw:
            continue
        try:
            p = Path(raw).expanduser().resolve()
            dirs.append(p if p.is_dir() else p.parent)
        except Exception:  # noqa: BLE001
            pass
    meipass = getattr(sys, "_MEIPASS", None)
    if meipass:
        dirs.append(Path(meipass))
    try:
        repo_root = Path(__file__).resolve().parents[4]
        dirs.append(repo_root / "vendor" / "windows-rtlsdr")
    except Exception:  # noqa: BLE001
        pass
    seen: set[str] = set()
    for directory in dirs:
        key = str(directory).lower()
        if key in seen:
            continue
        seen.add(key)
        for name in names:
            candidate = directory / name
            if candidate.is_file():
                out.append(candidate)
    return out


def _configure_lib(lib: C.CDLL) -> C.CDLL:
    vp = C.c_void_p
    lib.rtlsdr_get_device_count.argtypes = []
    lib.rtlsdr_get_device_count.restype = C.c_uint32
    lib.rtlsdr_get_device_name.argtypes = [C.c_uint32]
    lib.rtlsdr_get_device_name.restype = C.c_char_p
    lib.rtlsdr_open.argtypes = [C.POINTER(vp), C.c_uint32]
    lib.rtlsdr_open.restype = C.c_int
    lib.rtlsdr_close.argtypes = [vp]
    lib.rtlsdr_close.restype = C.c_int
    lib.rtlsdr_set_sample_rate.argtypes = [vp, C.c_uint32]
    lib.rtlsdr_set_sample_rate.restype = C.c_int
    lib.rtlsdr_get_sample_rate.argtypes = [vp]
    lib.rtlsdr_get_sample_rate.restype = C.c_uint32
    lib.rtlsdr_set_center_freq.argtypes = [vp, C.c_uint32]
    lib.rtlsdr_set_center_freq.restype = C.c_int
    lib.rtlsdr_get_center_freq.argtypes = [vp]
    lib.rtlsdr_get_center_freq.restype = C.c_uint32
    lib.rtlsdr_set_tuner_gain_mode.argtypes = [vp, C.c_int]
    lib.rtlsdr_set_tuner_gain_mode.restype = C.c_int
    lib.rtlsdr_get_tuner_gain.argtypes = [vp]
    lib.rtlsdr_get_tuner_gain.restype = C.c_int
    lib.rtlsdr_get_tuner_gains.argtypes = [vp, C.POINTER(C.c_int)]
    lib.rtlsdr_get_tuner_gains.restype = C.c_int
    lib.rtlsdr_set_tuner_gain.argtypes = [vp, C.c_int]
    lib.rtlsdr_set_tuner_gain.restype = C.c_int
    lib.rtlsdr_set_agc_mode.argtypes = [vp, C.c_int]
    lib.rtlsdr_set_agc_mode.restype = C.c_int
    for _name in (
        "rtlsdr_set_bias_tee",
        "rtlsdr_set_offset_tuning",
        "rtlsdr_set_direct_sampling",
    ):
        _fn = getattr(lib, _name, None)
        if _fn is not None:
            _fn.argtypes = [vp, C.c_int]
            _fn.restype = C.c_int
    lib.rtlsdr_set_freq_correction.argtypes = [vp, C.c_int]
    lib.rtlsdr_set_freq_correction.restype = C.c_int
    lib.rtlsdr_reset_buffer.argtypes = [vp]
    lib.rtlsdr_reset_buffer.restype = C.c_int
    lib.rtlsdr_get_tuner_type.argtypes = [vp]
    lib.rtlsdr_get_tuner_type.restype = C.c_int
    lib.rtlsdr_cancel_async.argtypes = [vp]
    lib.rtlsdr_cancel_async.restype = C.c_int
    lib.rtlsdr_read_async.argtypes = [vp, _READ_CB, vp, C.c_uint32, C.c_uint32]
    lib.rtlsdr_read_async.restype = C.c_int
    return lib


def _load_library() -> C.CDLL | None:
    global _LIB, _LIB_PATH, _LIB_FAILED
    with _LIB_LOCK:
        if _LIB is not None:
            return _LIB
        if _LIB_FAILED:
            return None
        candidates = _candidate_libraries()
        if os.name != "nt":
            found = ctypes.util.find_library("rtlsdr")
            if found:
                candidates.append(Path(found))
        for path in candidates:
            try:
                if os.name == "nt":
                    with contextlib.suppress(Exception):
                        _DLL_DIRS.append(os.add_dll_directory(str(path.parent)))
                lib = C.CDLL(str(path))
                _configure_lib(lib)
                _LIB = lib
                _LIB_PATH = str(path)
                log.info("librtlsdr loaded: %s", _LIB_PATH)
                return lib
            except Exception as exc:  # noqa: BLE001
                log.debug("cannot load librtlsdr from %s: %s", path, exc)
        _LIB_FAILED = True
        return None


def library_path() -> str:
    _load_library()
    return _LIB_PATH


def rtlsdr_direct_count() -> int:
    """Number of RTL-SDR dongles visible through librtlsdr (0 if unavailable)."""
    lib = _load_library()
    if lib is None:
        return 0
    try:
        return int(lib.rtlsdr_get_device_count())
    except Exception as exc:  # noqa: BLE001
        log.debug("librtlsdr enumeration failed: %s", exc)
        return 0


def _parse_gain_db(raw: object) -> float | None:
    if raw is None:
        return None
    if isinstance(raw, str):
        text = raw.strip().lower()
        if text in ("", "auto"):
            return None
        try:
            raw = float(text.replace(",", "."))
        except ValueError:
            return None
    try:
        value = float(raw)
    except (TypeError, ValueError):
        return None
    return value if math.isfinite(value) else None


class RtlSdrDevice(RtltcpDevice):
    """RTL-SDR receiver driven directly through librtlsdr's async API."""

    def __init__(
        self,
        dev_id: str = "rtlsdr0",
        index: int = 0,
        sample_rate: int | None = None,
        gain: float | None = None,
        ppm: float = 0.0,
    ) -> None:
        rate = int(sample_rate or config.RTL_SAMPLE_RATE or 2_400_000)
        rate = max(RTL_MIN_RATE, min(RTL_MAX_RATE, rate))
        gain_db = _parse_gain_db(gain)
        super().__init__("librtlsdr", 0, dev_id=dev_id, sample_rate=rate, gain=None)
        self._index = int(index)
        self._gain_db = gain_db
        self._ppm = float(ppm or 0.0)
        self._bias_tee = False
        self._offset_tuning = False
        self._direct_sampling = 0
        self._digital_agc = False
        self._lib: C.CDLL | None = None
        self._handle: C.c_void_p | None = None
        self._reader_thread: threading.Thread | None = None
        self._read_cb = _READ_CB(self._on_read)
        self._raw_lock = threading.Lock()
        self._raw_buf = bytearray()
        self._raw_notified = False
        self._cb_event: asyncio.Event | None = None
        self._loop: asyncio.AbstractEventLoop | None = None
        self._failed: str | None = None
        self._closing = False
        self._opened = False
        self._freq = 0
        self.info = SdrInfo(
            id=dev_id,
            name=f"RTL-SDR (librtlsdr) #{self._index}",
            driver="rtlsdr",
            min_freq=RTL_MIN_FREQ,
            max_freq=RTL_MAX_FREQ,
            sample_rate=rate,
            tuner="",
            max_sample_rate=RTL_MAX_RATE,
            gain_db=round(gain_db, 1) if gain_db is not None else None,
        )
        self.max_sample_rate = RTL_MAX_RATE
        self.restart_source = None

    # -- lifecycle -------------------------------------------------------
    def _apply_rate_sync(self, hz: int) -> bool:
        lib, handle = self._lib, self._handle
        if lib is None or handle is None:
            return False
        rc = int(lib.rtlsdr_set_sample_rate(handle, int(hz)))
        return rc >= 0

    def _apply_gain_sync(self) -> bool:
        lib, handle = self._lib, self._handle
        if lib is None or handle is None:
            return False
        db = self._gain_db
        if db is None:
            # Same semantics as rtl_tcp's gain mode 0: automatic R820T gain.
            rc = int(lib.rtlsdr_set_tuner_gain_mode(handle, 0))
            self.info.gain_db = None
            return rc >= 0
        target = int(round(max(0.0, min(50.0, float(db))) * 10.0))
        chosen = target
        with contextlib.suppress(Exception):
            count = int(lib.rtlsdr_get_tuner_gains(handle, None))
            if count > 0:
                gains = (C.c_int * count)()
                got = int(lib.rtlsdr_get_tuner_gains(handle, gains))
                values = [int(gains[i]) for i in range(max(0, min(got, count)))]
                if values:
                    chosen = min(values, key=lambda value: abs(value - target))
        ok_mode = int(lib.rtlsdr_set_tuner_gain_mode(handle, 1)) >= 0
        ok_gain = int(lib.rtlsdr_set_tuner_gain(handle, int(chosen))) >= 0
        self.info.gain_db = round(chosen / 10.0, 1)
        return ok_mode and ok_gain

    def _apply_hardware_options_sync(self) -> bool:
        lib, handle = self._lib, self._handle
        if lib is None or handle is None:
            return False
        ok = True
        try:
            if int(lib.rtlsdr_set_freq_correction(handle, int(round(self._ppm)))) < 0:
                ok = False
        except Exception:  # noqa: BLE001
            ok = False
        for name, enabled in (
            ("rtlsdr_set_bias_tee", bool(self._bias_tee)),
            ("rtlsdr_set_offset_tuning", bool(self._offset_tuning)),
            ("rtlsdr_set_agc_mode", bool(self._digital_agc)),
        ):
            fn = getattr(lib, name, None)
            if fn is None:
                ok = False
                continue
            try:
                if int(fn(handle, 1 if enabled else 0)) < 0:
                    ok = False
            except Exception:  # noqa: BLE001
                ok = False
        fn = getattr(lib, "rtlsdr_set_direct_sampling", None)
        if fn is None:
            ok = False
        else:
            try:
                if int(fn(handle, int(self._direct_sampling))) < 0:
                    ok = False
            except Exception:  # noqa: BLE001
                ok = False
        return ok

    def hardware_options(self) -> dict:
        return {
            "ppm": int(round(self._ppm)),
            "ppm_supported": True,
            "bias_tee": bool(self._bias_tee),
            "bias_tee_supported": True,
            "offset_tuning": bool(self._offset_tuning),
            "offset_tuning_supported": True,
            "direct_sampling": int(self._direct_sampling),
            "direct_sampling_supported": True,
            "digital_agc": bool(self._digital_agc),
            "digital_agc_supported": True,
        }

    async def set_hardware_option(self, key: str, value: object) -> bool:
        key = str(key or "").strip().lower()
        if key == "ppm":
            parsed = parse_option_int(value, -1000, 1000)
            if parsed is None:
                return False
            self._ppm = float(parsed)
            self.ppm = parsed
        elif key in ("bias_tee", "offset_tuning", "digital_agc"):
            parsed = parse_option_bool(value)
            if parsed is None:
                return False
            setattr(self, f"_{key}", parsed)
        elif key == "direct_sampling":
            parsed = parse_option_int(value, 0, 2)
            if parsed is None:
                return False
            self._direct_sampling = parsed
        else:
            return False
        if self._opened and self._lib is not None and self._handle is not None:
            ok = await asyncio.to_thread(self._apply_hardware_options_sync)
            if not ok:
                return False
        self._reset_spectrum_filters()
        return True

    async def open(self) -> None:
        if self._opened and self._handle is not None:
            return
        lib = _load_library()
        if lib is None:
            raise RuntimeError("librtlsdr library not found")
        handle = C.c_void_p()
        rc = int(lib.rtlsdr_open(C.byref(handle), int(self._index)))
        if rc != 0 or not handle.value:
            raise RuntimeError(f"rtlsdr_open({self._index}) failed ({rc})")
        self._lib = lib
        self._handle = handle
        self._failed = None
        self._closing = False
        self._opened = True
        try:
            tuner_id = int(lib.rtlsdr_get_tuner_type(handle))
            tuner = _TUNER_NAMES.get(tuner_id, f"Tuner {tuner_id}")
            self.tuner_name = tuner
            self.info.tuner = tuner
            raw_name = lib.rtlsdr_get_device_name(int(self._index))
            if raw_name:
                self.info.name = f"RTL-SDR {raw_name.decode('utf-8', 'replace')}"
            self.info.sample_rate = int(self.sample_rate)
            self.info.max_sample_rate = RTL_MAX_RATE
            self.max_sample_rate = RTL_MAX_RATE
            self._apply_rate_sync(self.sample_rate)
            self._apply_gain_sync()
            with contextlib.suppress(Exception):
                self._apply_hardware_options_sync()
            if self._freq:
                with contextlib.suppress(Exception):
                    lib.rtlsdr_set_center_freq(handle, int(self._freq))
            with self._raw_lock:
                self._raw_buf.clear()
                self._raw_notified = False
            loop = asyncio.get_running_loop()
            self._loop = loop
            self._cb_event = asyncio.Event()
            with contextlib.suppress(Exception):
                lib.rtlsdr_reset_buffer(handle)
            thread = threading.Thread(
                target=self._async_worker,
                args=(lib, handle),
                name=f"rtlsdr-rx-{self._index}",
                daemon=True,
            )
            self._reader_thread = thread
            thread.start()
            self.info.connected = True
        except BaseException:
            await self.close()
            raise

    def _async_worker(self, lib: C.CDLL, handle: C.c_void_p) -> None:
        rc = -1
        try:
            rc = int(lib.rtlsdr_read_async(handle, self._read_cb, None, 0, 0))
        except Exception as exc:  # noqa: BLE001
            log.debug("librtlsdr async worker failed: %s", exc)
            rc = -999
        if not self._closing and rc != 0:
            self._failed = f"librtlsdr stream stopped ({rc})"
            self._wake_event()

    def _wake_event(self) -> None:
        loop, event = self._loop, self._cb_event
        if loop is not None and event is not None:
            with contextlib.suppress(Exception):
                loop.call_soon_threadsafe(event.set)

    def _on_read(self, buf, length, _ctx) -> None:
        if self._closing or not self._opened:
            return
        try:
            data = C.string_at(buf, int(length))
        except Exception:  # noqa: BLE001
            return
        if not data:
            return
        wake = False
        with self._raw_lock:
            if self._closing:
                return
            self._raw_buf.extend(data)
            keep = max(self._block * 8, 262_144)
            if len(self._raw_buf) > keep:
                del self._raw_buf[:-keep]
            if len(self._raw_buf) >= self._block and not self._raw_notified:
                self._raw_notified = True
                wake = True
        if wake:
            self._wake_event()

    async def close(self) -> None:
        self._closing = True
        self._opened = False
        lib, handle = self._lib, self._handle
        thread, self._reader_thread = self._reader_thread, None
        if lib is not None and handle is not None:
            with contextlib.suppress(Exception):
                lib.rtlsdr_cancel_async(handle)
        self._wake_event()
        if thread is not None and thread.is_alive():
            with contextlib.suppress(Exception):
                await asyncio.to_thread(thread.join, 1.5)
        if lib is not None and handle is not None:
            with contextlib.suppress(Exception):
                lib.rtlsdr_close(handle)
        self._handle = None
        self._lib = None
        self._loop = None
        self._cb_event = None
        with self._raw_lock:
            self._raw_buf.clear()
            self._raw_notified = False
        self.info.connected = False

    # -- transport -------------------------------------------------------
    async def _take_block(self) -> bytes:
        event = self._cb_event
        while True:
            if self._closing:
                raise ConnectionError("RTL-SDR closed")
            if self._failed:
                raise ConnectionError(self._failed)
            if not self._opened or event is None:
                raise ConnectionError("RTL-SDR is not open")
            event.clear()
            got: bytes | None = None
            with self._raw_lock:
                if len(self._raw_buf) >= self._block:
                    got = bytes(self._raw_buf[:self._block])
                    del self._raw_buf[:self._block]
                    self._raw_notified = len(self._raw_buf) >= self._block
                else:
                    self._raw_notified = False
            if got is not None:
                await asyncio.sleep(0)
                return got
            try:
                await asyncio.wait_for(event.wait(), timeout=2.0)
            except asyncio.TimeoutError as exc:
                if self._closing:
                    raise ConnectionError("RTL-SDR closed") from exc
                if self._failed:
                    raise ConnectionError(self._failed) from exc
                raise ConnectionError("RTL-SDR stream timeout") from exc

    async def read(self) -> AudioChunk:
        raw = await self._take_block()
        compute_mode = getattr(self, "_compute_mode", "full")

        def _process() -> AudioChunk:
            iq = parse_cu8_iq(raw)
            chunk = self._demod_iq(iq)
            chunk.iq_cu8 = raw
            if compute_mode == "spectrum":
                chunk.raw_iq = iq
                chunk.raw_iq_scale = 1.0
            return chunk

        return await run_dsp_thread(_process)

    async def skip(self) -> None:
        await self._take_block()

    async def drain(self, quiet: float = 0.02, budget: float = 0.08) -> int:
        with self._raw_lock:
            discarded = len(self._raw_buf)
            self._raw_buf.clear()
            self._raw_notified = False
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
        self._freq = int(freq)
        self._offset_hz = 0.0
        self._mix_phase = 0.0
        self._iq_tail = np.zeros(0, dtype=np.complex64)
        self._decim_tail = np.zeros(0, dtype=np.complex64)
        if changed:
            self._reset_spectrum_filters()
            lib, handle = self._lib, self._handle
            if lib is not None and handle is not None and self._opened:
                rc = int(lib.rtlsdr_set_center_freq(handle, int(freq)))
                if rc < 0:
                    raise RuntimeError(f"rtlsdr_set_center_freq({freq}) failed ({rc})")

    async def set_gain(self, db: float | None) -> bool:
        parsed = _parse_gain_db(db)
        if db is not None and parsed is None:
            return False
        if parsed is not None:
            parsed = max(0.0, min(50.0, parsed))
        self._gain_db = parsed
        self.gain = int(round(parsed * 10)) if parsed is not None else None
        self.info.gain_db = round(parsed, 1) if parsed is not None else None
        if self._opened and self._lib is not None and self._handle is not None:
            with contextlib.suppress(Exception):
                self._apply_gain_sync()
        self._reset_spectrum_filters()
        return True

    async def set_sample_rate(self, hz: int) -> bool:
        hz = int(hz)
        if hz < RTL_MIN_RATE or hz > RTL_MAX_RATE:
            return False
        if self._opened and self._lib is not None and self._handle is not None:
            if not self._apply_rate_sync(hz):
                return False
        self.sample_rate = hz
        self.info.sample_rate = hz
        self._block = self._block_bytes(hz)
        self._iq_tail = np.zeros(0, dtype=np.complex64)
        self._audio_tail = np.zeros(0, dtype=np.float32)
        self._base_tail = np.zeros(0, dtype=np.float32)
        self._decim_tail = np.zeros(0, dtype=np.complex64)
        self._reset_spectrum_filters()
        self._filter_cache.clear()
        self._deemph = 0.0
        with self._raw_lock:
            self._raw_buf.clear()
            self._raw_notified = False
        await asyncio.sleep(0.03)
        return True

    def set_offset(self, hz: float) -> bool:
        # Reuse the base software VFO state reset (no hardware command).
        try:
            value = float(hz)
        except (TypeError, ValueError):
            return False
        limit = self.sample_rate * 0.47
        value = max(-limit, min(limit, value))
        self._offset_hz = value
        self._mix_phase = 0.0
        self._iq_tail = np.zeros(0, dtype=np.complex64)
        self._audio_tail = np.zeros(0, dtype=np.float32)
        self._base_tail = np.zeros(0, dtype=np.float32)
        self._decim_tail = np.zeros(0, dtype=np.complex64)
        return True
