# SPDX-License-Identifier: GPL-3.0-or-later
"""Native SDRplay RSP backend through the SDRplay API 3.x.

The SDRplay API is loaded with ``ctypes`` so the same server code runs on
Windows and Linux without extra Python packages or a SoapySDR installation.
The native callback is buffered into ~68 ms IQ blocks and demodulated by the
same numpy DSP used by the rtl_tcp backend.
"""
from __future__ import annotations

import asyncio
import contextlib
import ctypes as C
import ctypes.util
import logging
import math
import os
import subprocess
import sys
import threading
import time
from collections import deque
from pathlib import Path

import numpy as np

from ..models import SdrInfo
from .base import run_dsp_thread
from .rtltcp import RtltcpDevice

log = logging.getLogger(__name__)

SDRPLAY_MIN_RATE = 2_000_000
SDRPLAY_MAX_RATE = 3_200_000
_SDRPLAY_FULL_SCALE = 32768.0

# SDRplay API reason-for-update bits.
_UPDATE_DEV_FS = 0x00000001
_UPDATE_TUNER_GR = 0x00008000
_UPDATE_TUNER_FRF = 0x00020000
_UPDATE_TUNER_BW_TYPE = 0x00040000
_UPDATE_CTRL_AGC = 0x01000000
_UPDATE_OVERLOAD_ACK = 0x04000000

_TUNER_A = 1
_TUNER_B = 2

# sdrplay_api_Bw_MHzT
_BW_1_536 = 1536
_BW_5_000 = 5000

_IF_ZERO = 0
_LO_AUTO = 1
_AGC_50HZ = 2
_AGC_SETPOINT_DBFS = -35
_MIN_GR_NORMAL = 20


# ---------------------------------------------------------------------------
# ctypes definitions matching the public SDRplay API 3.x headers
# ---------------------------------------------------------------------------
class _DeviceT(C.Structure):
    _fields_ = [
        ("SerNo", C.c_char * 64),
        ("hwVer", C.c_ubyte),
        ("tuner", C.c_int),
        ("rspDuoMode", C.c_int),
        ("valid", C.c_ubyte),
        ("rspDuoSampleFreq", C.c_double),
        ("dev", C.c_void_p),
    ]


class _FsFreqT(C.Structure):
    _fields_ = [("fsHz", C.c_double), ("syncUpdate", C.c_ubyte), ("reCal", C.c_ubyte)]


class _SyncUpdateT(C.Structure):
    _fields_ = [("sampleNum", C.c_uint), ("period", C.c_uint)]


class _ResetFlagsT(C.Structure):
    _fields_ = [
        ("resetGainUpdate", C.c_ubyte),
        ("resetRfUpdate", C.c_ubyte),
        ("resetFsUpdate", C.c_ubyte),
    ]


class _Rsp1aParamsT(C.Structure):
    _fields_ = [("rfNotchEnable", C.c_ubyte), ("rfDabNotchEnable", C.c_ubyte)]


class _Rsp2ParamsT(C.Structure):
    _fields_ = [("extRefOutputEn", C.c_ubyte)]


class _RspDuoParamsT(C.Structure):
    _fields_ = [("extRefOutputEn", C.c_int)]


class _RspDxParamsT(C.Structure):
    _fields_ = [
        ("hdrEnable", C.c_ubyte),
        ("biasTEnable", C.c_ubyte),
        ("antennaSel", C.c_int),
        ("rfNotchEnable", C.c_ubyte),
        ("rfDabNotchEnable", C.c_ubyte),
    ]


class _DevParamsT(C.Structure):
    _fields_ = [
        ("ppm", C.c_double),
        ("fsFreq", _FsFreqT),
        ("syncUpdate", _SyncUpdateT),
        ("resetFlags", _ResetFlagsT),
        ("mode", C.c_int),
        ("samplesPerPkt", C.c_uint),
        ("rsp1aParams", _Rsp1aParamsT),
        ("rsp2Params", _Rsp2ParamsT),
        ("rspDuoParams", _RspDuoParamsT),
        ("rspDxParams", _RspDxParamsT),
    ]


class _GainValuesT(C.Structure):
    _fields_ = [("curr", C.c_float), ("max", C.c_float), ("min", C.c_float)]


class _GainT(C.Structure):
    _fields_ = [
        ("gRdB", C.c_int),
        ("LNAstate", C.c_ubyte),
        ("syncUpdate", C.c_ubyte),
        ("minGr", C.c_int),
        ("gainVals", _GainValuesT),
    ]


class _RfFreqT(C.Structure):
    _fields_ = [("rfHz", C.c_double), ("syncUpdate", C.c_ubyte)]


class _DcOffsetTunerT(C.Structure):
    _fields_ = [
        ("dcCal", C.c_ubyte),
        ("speedUp", C.c_ubyte),
        ("trackTime", C.c_int),
        ("refreshRateTime", C.c_int),
    ]


class _TunerParamsT(C.Structure):
    _fields_ = [
        ("bwType", C.c_int),
        ("ifType", C.c_int),
        ("loMode", C.c_int),
        ("gain", _GainT),
        ("rfFreq", _RfFreqT),
        ("dcOffsetTuner", _DcOffsetTunerT),
    ]


class _DcOffsetT(C.Structure):
    _fields_ = [("DCenable", C.c_ubyte), ("IQenable", C.c_ubyte)]


class _DecimationT(C.Structure):
    _fields_ = [
        ("enable", C.c_ubyte),
        ("decimationFactor", C.c_ubyte),
        ("wideBandSignal", C.c_ubyte),
    ]


class _AgcT(C.Structure):
    _fields_ = [
        ("enable", C.c_int),
        ("setPoint_dBfs", C.c_int),
        ("attack_ms", C.c_ushort),
        ("decay_ms", C.c_ushort),
        ("decay_delay_ms", C.c_ushort),
        ("decay_threshold_dB", C.c_ushort),
        ("syncUpdate", C.c_int),
    ]


class _ControlParamsT(C.Structure):
    _fields_ = [
        ("dcOffset", _DcOffsetT),
        ("decimation", _DecimationT),
        ("agc", _AgcT),
        ("adsbMode", C.c_int),
    ]


class _Rsp1aTunerParamsT(C.Structure):
    _fields_ = [("biasTEnable", C.c_ubyte)]


class _Rsp2TunerParamsT(C.Structure):
    _fields_ = [
        ("biasTEnable", C.c_ubyte),
        ("amPortSel", C.c_int),
        ("antennaSel", C.c_int),
        ("rfNotchEnable", C.c_ubyte),
    ]


class _RspDuoResetSlaveFlagsT(C.Structure):
    _fields_ = [("resetGainUpdate", C.c_ubyte), ("resetRfUpdate", C.c_ubyte)]


class _RspDuoTunerParamsT(C.Structure):
    _fields_ = [
        ("biasTEnable", C.c_ubyte),
        ("tuner1AmPortSel", C.c_int),
        ("tuner1AmNotchEnable", C.c_ubyte),
        ("rfNotchEnable", C.c_ubyte),
        ("rfDabNotchEnable", C.c_ubyte),
        ("resetSlaveFlags", _RspDuoResetSlaveFlagsT),
    ]


class _RspDxTunerParamsT(C.Structure):
    _fields_ = [("hdrBw", C.c_int)]


class _RxChannelParamsT(C.Structure):
    _fields_ = [
        ("tunerParams", _TunerParamsT),
        ("ctrlParams", _ControlParamsT),
        ("rsp1aTunerParams", _Rsp1aTunerParamsT),
        ("rsp2TunerParams", _Rsp2TunerParamsT),
        ("rspDuoTunerParams", _RspDuoTunerParamsT),
        ("rspDxTunerParams", _RspDxTunerParamsT),
    ]


class _DeviceParamsT(C.Structure):
    _fields_ = [
        ("devParams", C.POINTER(_DevParamsT)),
        ("rxChannelA", C.POINTER(_RxChannelParamsT)),
        ("rxChannelB", C.POINTER(_RxChannelParamsT)),
    ]


class _StreamCbParamsT(C.Structure):
    _fields_ = [
        ("firstSampleNum", C.c_uint),
        ("grChanged", C.c_int),
        ("rfChanged", C.c_int),
        ("fsChanged", C.c_int),
        ("numSamples", C.c_uint),
    ]


class _GainCbParamT(C.Structure):
    _fields_ = [("gRdB", C.c_uint), ("lnaGRdB", C.c_uint), ("currGain", C.c_double)]


class _PowerOverloadCbParamT(C.Structure):
    _fields_ = [("powerOverloadChangeType", C.c_int)]


class _RspDuoModeCbParamT(C.Structure):
    _fields_ = [("modeChangeType", C.c_int)]


class _EventParamsT(C.Union):
    _fields_ = [
        ("gainParams", _GainCbParamT),
        ("powerOverloadParams", _PowerOverloadCbParamT),
        ("rspDuoModeParams", _RspDuoModeCbParamT),
    ]


_STREAM_CB = C.CFUNCTYPE(
    None,
    C.POINTER(C.c_short),
    C.POINTER(C.c_short),
    C.POINTER(_StreamCbParamsT),
    C.c_uint,
    C.c_uint,
    C.c_void_p,
)
_EVENT_CB = C.CFUNCTYPE(
    None, C.c_int, C.c_int, C.POINTER(_EventParamsT), C.c_void_p
)


class _CallbackFnsT(C.Structure):
    _fields_ = [
        ("StreamACbFn", _STREAM_CB),
        ("StreamBCbFn", _STREAM_CB),
        ("EventCbFn", _EVENT_CB),
    ]


def _library_candidates() -> list[str]:
    env = os.environ.get("SDRSCAN_SDRPLAY_API") or os.environ.get("SDRPLAY_API")
    out: list[str] = []
    if env:
        out.append(env)
    if os.name == "nt":
        pf = os.environ.get("ProgramFiles", r"C:\Program Files")
        pf86 = os.environ.get("ProgramFiles(x86)", r"C:\Program Files (x86)")
        out += [
            str(Path(pf) / "SDRplay" / "API" / "x64" / "sdrplay_api.dll"),
            str(Path(pf86) / "SDRplay" / "API" / "x64" / "sdrplay_api.dll"),
        ]
        # Bundled beside the server executable (if provided by an installer).
        for base in (Path(sys.executable).resolve().parent, Path(__file__).resolve().parent.parent):
            out += [
                str(base / "sdrplay" / "API" / "x64" / "sdrplay_api.dll"),
                str(base / "API" / "x64" / "sdrplay_api.dll"),
                str(base / "sdrplay_api.dll"),
            ]
        out += ["sdrplay_api.dll"]
    else:
        found = ctypes.util.find_library("sdrplay_api")
        if found:
            out.append(found)
        out += [
            "libsdrplay_api.so",
            "/usr/local/lib/libsdrplay_api.so",
            "/usr/local/lib/libsdrplay_api.so.3",
            "/usr/lib/libsdrplay_api.so",
            "/usr/lib/x86_64-linux-gnu/libsdrplay_api.so",
        ]
    return out


def find_sdrplay_library() -> str | None:
    for candidate in _library_candidates():
        if not candidate:
            continue
        p = Path(candidate)
        if p.is_absolute() and not p.exists():
            continue
        try:
            # Touch-load to verify dependencies (service/driver may still be
            # absent, which is reported later by Open/GetDevices).
            if os.name == "nt":
                C.WinDLL(candidate)
            else:
                C.CDLL(candidate)
            return candidate
        except OSError:
            continue
    return None


def _bind(lib) -> None:
    lib.sdrplay_api_Open.restype = C.c_int
    lib.sdrplay_api_Close.restype = C.c_int
    lib.sdrplay_api_ApiVersion.argtypes = [C.POINTER(C.c_float)]
    lib.sdrplay_api_ApiVersion.restype = C.c_int
    lib.sdrplay_api_LockDeviceApi.restype = C.c_int
    lib.sdrplay_api_UnlockDeviceApi.restype = C.c_int
    lib.sdrplay_api_GetDevices.argtypes = [C.POINTER(_DeviceT), C.POINTER(C.c_uint), C.c_uint]
    lib.sdrplay_api_GetDevices.restype = C.c_int
    lib.sdrplay_api_SelectDevice.argtypes = [C.POINTER(_DeviceT)]
    lib.sdrplay_api_SelectDevice.restype = C.c_int
    lib.sdrplay_api_ReleaseDevice.argtypes = [C.POINTER(_DeviceT)]
    lib.sdrplay_api_ReleaseDevice.restype = C.c_int
    lib.sdrplay_api_GetErrorString.argtypes = [C.c_int]
    lib.sdrplay_api_GetErrorString.restype = C.c_char_p
    lib.sdrplay_api_GetDeviceParams.argtypes = [C.c_void_p, C.POINTER(C.POINTER(_DeviceParamsT))]
    lib.sdrplay_api_GetDeviceParams.restype = C.c_int
    lib.sdrplay_api_Init.argtypes = [C.c_void_p, C.POINTER(_CallbackFnsT), C.c_void_p]
    lib.sdrplay_api_Init.restype = C.c_int
    lib.sdrplay_api_Uninit.argtypes = [C.c_void_p]
    lib.sdrplay_api_Uninit.restype = C.c_int
    lib.sdrplay_api_Update.argtypes = [C.c_void_p, C.c_int, C.c_int, C.c_int]
    lib.sdrplay_api_Update.restype = C.c_int


# Process-wide API handle.  sdrplay_api_Open/Close are reference counted on
# the service side; calling Close while another receiver in this process is
# streaming (or spamming Open/Close from hot-plug polling) can destabilise the
# SDRplay service.  All receivers and enumeration share one open handle.
_API_LOCK = threading.Lock()
_API_LIB = None
_API_PATH: str | None = None
_API_REFS = 0
_LAST_SERVICE_TRY = 0.0


def _error_text(lib, code: int) -> str:
    try:
        text = lib.sdrplay_api_GetErrorString(code)
        if text:
            return f"{text.decode('utf-8', 'replace')} ({code})"
    except Exception:  # noqa: BLE001
        pass
    return f"SDRplay API error ({code})"


def _try_start_service() -> bool:
    """Best-effort restart of a stopped/crashed SDRplay Windows service."""
    global _LAST_SERVICE_TRY
    if os.name != "nt":
        return False
    now = time.monotonic()
    if now - _LAST_SERVICE_TRY < 15.0:
        return False
    _LAST_SERVICE_TRY = now
    try:
        kwargs: dict = {"capture_output": True, "text": True, "timeout": 6}
        if hasattr(subprocess, "CREATE_NO_WINDOW"):
            kwargs["creationflags"] = subprocess.CREATE_NO_WINDOW
        res = subprocess.run(["sc.exe", "start", "SDRplayAPIService"], **kwargs)
        if res.returncode == 0:
            log.info("SDRplay: started service SDRplayAPIService")
            time.sleep(0.8)
            return True
        out = str(res.stdout or "") + str(res.stderr or "")
        if res.returncode == 1056 or "RUNNING" in out.upper():
            return True
        log.debug("SDRplay service start failed (%s): %s", res.returncode, out.strip()[:200])
    except Exception as exc:  # noqa: BLE001
        log.debug("SDRplay service start failed: %s", exc)
    return False


def _api_acquire(path: str | None = None):
    """Return a shared API library handle, opening the service if needed."""
    global _API_LIB, _API_PATH, _API_REFS
    resolved = path or find_sdrplay_library()
    if not resolved:
        raise RuntimeError(
            "SDRplay API not installed (sdrplay_api.dll / libsdrplay_api.so not found)"
        )
    with _API_LOCK:
        if _API_LIB is not None:
            _API_REFS += 1
            return _API_LIB
        lib = C.WinDLL(resolved) if os.name == "nt" else C.CDLL(resolved)
        _bind(lib)
        code = lib.sdrplay_api_Open()
        if code != 0 and os.name == "nt" and _try_start_service():
            code = lib.sdrplay_api_Open()
        if code != 0:
            msg = _error_text(lib, code)
            hint = ""
            if os.name == "nt":
                hint = (
                    " — перевірте службу SDRplayAPIService (зупинена/впала?) "
                    "або перевстановіть SDRplay API 3.15"
                )
            raise RuntimeError(f"SDRplay API open: {msg}{hint}")
        _API_LIB = lib
        _API_PATH = resolved
        _API_REFS = 1
        return lib


def _api_release(lib) -> None:
    """Drop one reference; close the service only after the last receiver."""
    global _API_LIB, _API_PATH, _API_REFS
    if lib is None:
        return
    with _API_LOCK:
        if _API_LIB is None or lib is not _API_LIB:
            return
        _API_REFS = max(0, _API_REFS - 1)
        if _API_REFS == 0:
            with contextlib.suppress(Exception):
                lib.sdrplay_api_Close()
            _API_LIB = None
            _API_PATH = None


def list_sdrplay_devices() -> list[dict]:
    """Enumerate connected SDRplay RSP receivers through the API.

    Returns an empty list when the API/service is not installed or no RSP is
    connected, so automatic discovery can simply skip SDRplay.
    """
    lib = None
    try:
        lib = _api_acquire()
        code = lib.sdrplay_api_LockDeviceApi()
        if code != 0:
            return []
        try:
            devices = (_DeviceT * 16)()
            count = C.c_uint(0)
            code = lib.sdrplay_api_GetDevices(devices, C.byref(count), 16)
            if code != 0:
                return []
            out: list[dict] = []
            seen: set[str] = set()
            for i in range(int(count.value)):
                d = devices[i]
                if not d.valid:
                    continue
                serial = bytes(d.SerNo).split(b"\0", 1)[0].decode("utf-8", "replace").strip()
                key = serial or f"#{i}"
                if key in seen:
                    continue
                seen.add(key)
                out.append(
                    {
                        "serial": serial,
                        "hw_ver": int(d.hwVer),
                        "tuner": int(d.tuner),
                        "index": i,
                    }
                )
            return out
        finally:
            with contextlib.suppress(Exception):
                lib.sdrplay_api_UnlockDeviceApi()
    except Exception as exc:  # noqa: BLE001 - discovery must never break startup
        log.debug("SDRplay enumeration failed: %s", exc)
        return []
    finally:
        _api_release(lib)


class SdrplayDevice(RtltcpDevice):
    """SDRplay RSP receiver using the native SDRplay API."""

    def __init__(
        self,
        dev_id: str = "sdrplay0",
        sample_rate: int = 2_400_000,
        gain: float | None = None,
        serial: str = "",
        ppm: float = 0.0,
    ) -> None:
        rate = max(SDRPLAY_MIN_RATE, min(SDRPLAY_MAX_RATE, int(sample_rate or 2_400_000)))
        super().__init__("sdrplay", 0, dev_id=dev_id, sample_rate=rate, gain=None)
        self.info = SdrInfo(
            id=dev_id,
            name="SDRplay RSP",
            driver="sdrplay",
            min_freq=10_000,
            max_freq=2_000_000_000,
            sample_rate=rate,
            tuner="SDRplay RSP",
            max_sample_rate=SDRPLAY_MAX_RATE,
            gain_db=round(float(gain), 1) if gain is not None else None,
        )
        self._gain_db = float(gain) if gain is not None else None
        self._serial = str(serial or "").strip()
        self._ppm = float(ppm or 0.0)
        self._block_samples = self._calc_block_samples(rate)
        self._block = self._block_samples * 2
        self._lib = None
        self._lib_path: str | None = None
        self._selected: _DeviceT | None = None
        self._params: C.POINTER(_DeviceParamsT) | None = None
        self._handle: int | None = None
        self._initialised = False
        self._api_acquired = False
        self._closing = False
        self._failed: str | None = None
        self._loop: asyncio.AbstractEventLoop | None = None
        self._cb_lock = threading.Lock()
        self._cb_i = bytearray()
        self._cb_q = bytearray()
        self._cb_samples = 0
        self._cb_notified = False
        self._cb_event: asyncio.Event | None = None
        self._cb_a = _STREAM_CB(self._on_stream)
        self._cb_b = _STREAM_CB(self._on_stream_b)
        self._cb_e = _EVENT_CB(self._on_event)
        self._fns: _CallbackFnsT | None = None
        self._last_error = ""
        self._api_version = ""
        self._wideband_iq = False
        self.info.name = "SDRplay RSP"

    def set_iq_recording_enabled(self, enabled: bool) -> None:
        # SDRplay always attaches cu8 IQ; nothing extra to toggle.
        pass

    def set_wideband_iq_enabled(self, enabled: bool) -> None:
        """Let the wideband scanner reuse this receiver's normalized IQ."""
        self._wideband_iq = bool(enabled)

    @staticmethod
    def _calc_block_samples(rate: int) -> int:
        return max(16_384, int(round(rate * 0.068)))

    def _status(self, code: int) -> str:
        try:
            text = self._lib.sdrplay_api_GetErrorString(code) if self._lib else None
            return f"{text.decode('utf-8', 'replace') if text else 'SDRplay API error'} ({code})"
        except Exception:  # noqa: BLE001
            return f"SDRplay API error ({code})"

    def _check(self, code: int, what: str) -> None:
        if code != 0:
            raise RuntimeError(f"{what}: {self._status(code)}")

    def _bw_for_rate(self, rate: int) -> int:
        # 5 MHz IF bandwidth keeps the full panorama for 2.4–3.2 MS/s; the
        # 1.536 MHz filter is enough at lower rates and is the API default.
        return _BW_5_000 if int(rate) >= 2_400_000 else _BW_1_536

    def _gain_fields(self) -> None:
        if self._params is None:
            return
        rx = self._params.contents.rxChannelA.contents
        gain = rx.tunerParams.gain
        if self._gain_db is None:
            rx.ctrlParams.agc.enable = _AGC_50HZ
            rx.ctrlParams.agc.setPoint_dBfs = _AGC_SETPOINT_DBFS
            gain.gRdB = 40
            gain.LNAstate = 0
            gain.minGr = _MIN_GR_NORMAL
        else:
            # Client gain 0…50 dB → SDRplay gain reduction 59…20 dB.
            level = max(0.0, min(50.0, float(self._gain_db)))
            gain.gRdB = int(round(59.0 - level * 39.0 / 50.0))
            gain.LNAstate = 0
            gain.minGr = _MIN_GR_NORMAL
            rx.ctrlParams.agc.enable = 0
            rx.ctrlParams.agc.setPoint_dBfs = _AGC_SETPOINT_DBFS
        gain.syncUpdate = 0

    def _update(self, reason: int, *, strict: bool = False) -> bool:
        if not self._initialised or self._handle is None or self._lib is None:
            return True
        code = self._lib.sdrplay_api_Update(self._handle, _TUNER_A, reason, 0)
        if code != 0:
            msg = self._status(code)
            log.warning("sdrplay update 0x%x failed: %s", reason, msg)
            if strict:
                raise RuntimeError(f"SDRplay update: {msg}")
            return False
        return True

    # -- native callbacks ------------------------------------------------
    def _on_stream(self, xi, xq, params, num_samples: int, reset: int, ctx) -> None:
        self._push_callback(xi, xq, num_samples, reset)

    def _on_stream_b(self, xi, xq, params, num_samples: int, reset: int, ctx) -> None:
        # RSPduo tuner B is not enabled by this single-tuner engine.
        pass

    def _push_callback(self, xi, xq, num_samples: int, reset: int) -> None:
        if not num_samples or self._closing:
            return
        try:
            ib = C.string_at(xi, int(num_samples) * 2)
            qb = C.string_at(xq, int(num_samples) * 2)
        except Exception:  # noqa: BLE001
            return
        wake = False
        with self._cb_lock:
            if reset:
                self._cb_i.clear()
                self._cb_q.clear()
                self._cb_samples = 0
                self._cb_notified = False
            self._cb_i.extend(ib)
            self._cb_q.extend(qb)
            self._cb_samples += int(num_samples)
            # Bound the queue if nobody reads for a while (e.g. during long
            # Alert/initialisation gaps): keep the newest few blocks.
            limit = self._block_samples * 12
            if self._cb_samples > limit:
                drop = self._cb_samples - self._block_samples * 4
                del self._cb_i[: drop * 2]
                del self._cb_q[: drop * 2]
                self._cb_samples -= drop
            if self._cb_samples >= self._block_samples and not self._cb_notified:
                self._cb_notified = True
                wake = True
        if wake and self._cb_event is not None and self._loop is not None:
            try:
                self._loop.call_soon_threadsafe(self._cb_event.set)
            except RuntimeError:
                pass

    def _on_event(self, event_id: int, tuner: int, params, ctx) -> None:
        # sdrplay_api_EventT: 0 gain, 1 overload, 2 device removed,
        # 3 RSPduo mode change, 4 device failure.
        if event_id in (2, 4):
            self._failed = "SDRplay device disconnected" if event_id == 2 else "SDRplay device failure"
            if self._cb_event is not None and self._loop is not None:
                with contextlib.suppress(RuntimeError):
                    self._loop.call_soon_threadsafe(self._cb_event.set)
        elif event_id == 1:
            log.info("SDRplay power overload notification")
            # Acknowledge so the API can recover.

    # -- lifecycle -------------------------------------------------------
    async def open(self) -> None:
        if self._initialised and self._handle is not None:
            return
        self._closing = False
        self._failed = None
        self._loop = asyncio.get_running_loop()
        self._cb_event = asyncio.Event()
        with self._cb_lock:
            self._cb_i.clear()
            self._cb_q.clear()
            self._cb_samples = 0
            self._cb_notified = False

        path = find_sdrplay_library()
        if not path:
            raise RuntimeError(
                "SDRplay API not installed (sdrplay_api.dll / libsdrplay_api.so not found)"
            )
        lib = _api_acquire(path)
        self._lib = lib
        self._lib_path = path
        self._api_acquired = True
        try:
            ver = C.c_float(0.0)
            if lib.sdrplay_api_ApiVersion(C.byref(ver)) == 0:
                self._api_version = f"{ver.value:.2f}"
            code = lib.sdrplay_api_LockDeviceApi()
            if code != 0:
                raise RuntimeError(f"SDRplay lock: {self._status(code)}")
            try:
                devices = (_DeviceT * 16)()
                count = C.c_uint(0)
                code = lib.sdrplay_api_GetDevices(devices, C.byref(count), 16)
                if code != 0:
                    raise RuntimeError(f"SDRplay enumerate: {self._status(code)}")
                chosen: _DeviceT | None = None
                for i in range(int(count.value)):
                    d = devices[i]
                    if not d.valid:
                        continue
                    serial = bytes(d.SerNo).split(b"\0", 1)[0].decode("utf-8", "replace").strip()
                    if self._serial and serial.lower() != self._serial.lower():
                        continue
                    chosen = d
                    break
                if chosen is None:
                    if self._serial:
                        raise RuntimeError(f"SDRplay RSP with serial {self._serial!r} not found")
                    raise RuntimeError("No SDRplay RSP device found")
                self._selected = chosen
                # RSPduo: choose single-tuner mode when available. Non-duo
                # devices report rspDuoMode=0 and are left untouched.
                if self._selected.rspDuoMode and (self._selected.rspDuoMode & 1):
                    self._selected.rspDuoMode = 1
                code = lib.sdrplay_api_SelectDevice(C.byref(self._selected))
                if code != 0:
                    self._selected = None
                    raise RuntimeError(f"SDRplay select: {self._status(code)}")
            finally:
                with contextlib.suppress(Exception):
                    lib.sdrplay_api_UnlockDeviceApi()

            handle = self._selected.dev
            if not handle:
                raise RuntimeError("SDRplay SelectDevice returned no handle")
            self._handle = int(handle)
            params = C.POINTER(_DeviceParamsT)()
            code = lib.sdrplay_api_GetDeviceParams(C.c_void_p(handle), C.byref(params))
            if code != 0 or not params:
                raise RuntimeError(f"SDRplay device params: {self._status(code)}")
            self._params = params
            if not params.contents.devParams or not params.contents.rxChannelA:
                raise RuntimeError("SDRplay device parameters are incomplete")

            dp = params.contents.devParams.contents
            dp.fsFreq.fsHz = float(self.sample_rate)
            dp.ppm = float(self._ppm)
            if hasattr(dp, "rspDuoParams") and hasattr(self._selected, "rspDuoSampleFreq"):
                with contextlib.suppress(Exception):
                    self._selected.rspDuoSampleFreq = float(self.sample_rate)
            rx = params.contents.rxChannelA.contents
            rx.tunerParams.bwType = self._bw_for_rate(self.sample_rate)
            rx.tunerParams.ifType = _IF_ZERO
            rx.tunerParams.loMode = _LO_AUTO
            rx.tunerParams.rfFreq.rfHz = float(self._freq or 100_000_000)
            self._gain_fields()

            self._fns = _CallbackFnsT(self._cb_a, self._cb_b, self._cb_e)
            code = lib.sdrplay_api_Init(C.c_void_p(handle), C.byref(self._fns), None)
            if code != 0:
                raise RuntimeError(f"SDRplay init: {self._status(code)}")
            self._initialised = True
            self._closing = False
            serial = self._selected.SerNo.split(b"\0", 1)[0].decode("utf-8", "replace").strip()
            self.info.name = f"SDRplay RSP {serial}".strip()
            if serial:
                # Upgrade a generic/placeholder id once the real serial is known
                # (also lets hot-plug detection avoid adding duplicates).
                self.info.id = f"sdrplay-{serial}"
            self.info.sample_rate = int(self.sample_rate)
            self.info.max_sample_rate = SDRPLAY_MAX_RATE
            self.info.gain_db = round(self._gain_db, 1) if self._gain_db is not None else None
            self.info.connected = True
            self._reset_stream_state()
            log.info(
                "connected to SDRplay API %s: %s (serial %s, %.1f MS/s)",
                getattr(self, "_api_version", "3.x"),
                self.info.name,
                serial,
                self.sample_rate / 1e6,
            )
        except BaseException:
            self._cleanup_after_failed_open()
            raise

    def _reset_stream_state(self) -> None:
        self._iq_tail = np.zeros(0, dtype=np.complex64)
        self._decim_tail = np.zeros(0, dtype=np.complex64)
        self._mix_phase = 0.0
        self._reset_spectrum_filters()
        with self._cb_lock:
            self._cb_i.clear()
            self._cb_q.clear()
            self._cb_samples = 0
            self._cb_notified = False

    def _cleanup_after_failed_open(self) -> None:
        lib, handle, selected = self._lib, self._handle, self._selected
        acquired = self._api_acquired
        self._initialised = False
        self._api_acquired = False
        self._closing = True
        self._handle = None
        self._selected = None
        self._params = None
        if lib is not None:
            with contextlib.suppress(Exception):
                if handle:
                    lib.sdrplay_api_Uninit(C.c_void_p(handle))
            if selected is not None:
                with contextlib.suppress(Exception):
                    lib.sdrplay_api_ReleaseDevice(C.byref(selected))
        if acquired:
            _api_release(lib)
        self._lib = None
        self._lib_path = None
        self._closing = False

    async def close(self) -> None:
        if self._closing and not self._handle:
            return
        self._closing = True
        lib, handle, selected = self._lib, self._handle, self._selected
        acquired = self._api_acquired
        was_init = self._initialised
        self._initialised = False
        self._api_acquired = False
        self._handle = None
        self._selected = None
        self._params = None
        self._loop = None
        if self._cb_event is not None:
            with contextlib.suppress(Exception):
                self._cb_event.set()
        if lib is not None:
            if was_init and handle:
                with contextlib.suppress(Exception):
                    lib.sdrplay_api_Uninit(C.c_void_p(handle))
            if selected is not None:
                with contextlib.suppress(Exception):
                    lib.sdrplay_api_ReleaseDevice(C.byref(selected))
        if acquired:
            _api_release(lib)
        self._lib = None
        self._lib_path = None
        self._closing = False
        with self._cb_lock:
            self._cb_i.clear()
            self._cb_q.clear()
            self._cb_samples = 0
            self._cb_notified = False
        self.info.connected = False

    # -- data path -------------------------------------------------------
    async def _take_iq_block(self) -> tuple[bytes, bytes]:
        block = self._block_samples
        event = self._cb_event
        while True:
            if self._failed:
                raise ConnectionError(self._failed)
            if not self._initialised:
                raise ConnectionError("SDRplay device is not open")
            got: tuple[bytes, bytes] | None = None
            with self._cb_lock:
                if self._cb_samples >= block:
                    ib = bytes(self._cb_i[: block * 2])
                    qb = bytes(self._cb_q[: block * 2])
                    del self._cb_i[: block * 2]
                    del self._cb_q[: block * 2]
                    self._cb_samples -= block
                    self._cb_notified = self._cb_samples >= block
                    got = (ib, qb)
                else:
                    self._cb_notified = False
            if got is not None:
                # The API callback thread can keep the buffer non-empty; yield
                # after each block so a tight read()/skip() loop can never
                # starve the event loop (scanner, stop command, WebSockets).
                await asyncio.sleep(0)
                return got
            if event is None:
                raise ConnectionError("SDRplay stream unavailable")
            event.clear()
            try:
                await asyncio.wait_for(event.wait(), timeout=1.0)
            except asyncio.TimeoutError as exc:
                if self._failed:
                    raise ConnectionError(self._failed) from exc
                raise ConnectionError("SDRplay stream timeout") from exc

    async def read(self):
        ib, qb = await self._take_iq_block()
        # The sample rate (and therefore the block size) can change while
        # _take_iq_block() is waiting for the API callback.  Drop a block
        # that was still sized for the previous rate instead of mixing it
        # with the new block length (raises a numpy broadcast error).
        while (len(ib) != self._block_samples * 2 or len(qb) != len(ib)) and not self._closing:
            ib, qb = await self._take_iq_block()
        n = len(ib) // 2
        if n <= 0:
            raise ConnectionError("SDRplay stream empty")

        def _process():
            i = np.frombuffer(ib, dtype="<i2").astype(np.float32) / _SDRPLAY_FULL_SCALE
            q = np.frombuffer(qb, dtype="<i2").astype(np.float32) / _SDRPLAY_FULL_SCALE
            iq = (i + 1j * q).astype(np.complex64, copy=False)
            # Live IQ recording keeps the existing cu8 format.
            iu = np.clip(i * 127.5 + 127.5, 0.0, 255.0).astype(np.uint8)
            qu = np.clip(q * 127.5 + 127.5, 0.0, 255.0).astype(np.uint8)
            raw = np.empty(n * 2, dtype=np.uint8)
            raw[0::2] = iu
            raw[1::2] = qu
            raw_iq = iq if self._wideband_iq else None
            chunk = self._demod_iq(iq)
            chunk.iq_cu8 = raw.tobytes()
            if raw_iq is not None:
                chunk.raw_iq = raw_iq
                chunk.raw_iq_scale = 1.0
            return chunk

        return await run_dsp_thread(_process)

    async def skip(self) -> None:
        await self._take_iq_block()

    async def drain(self, quiet: float = 0.02, budget: float = 0.08) -> int:
        with self._cb_lock:
            discarded = self._cb_samples
            self._cb_i.clear()
            self._cb_q.clear()
            self._cb_samples = 0
            self._cb_notified = False
        self._iq_tail = np.zeros(0, dtype=np.complex64)
        self._decim_tail = np.zeros(0, dtype=np.complex64)
        self._mix_phase = 0.0
        if self._cb_event is not None:
            with contextlib.suppress(Exception):
                self._cb_event.set()
        return discarded

    # -- control ---------------------------------------------------------
    async def tune(self, freq: int, mode: str) -> None:
        changed_mode = mode != self._mode
        if changed_mode:
            self._deemph = 0.0
            self._base_tail = np.zeros(0, dtype=np.float32)
            self._mode = mode
        changed = freq != self._freq or not self._freq
        if not changed and self._offset_hz == 0.0:
            return
        self._freq = int(freq)
        self._offset_hz = 0.0
        self._mix_phase = 0.0
        self._iq_tail = np.zeros(0, dtype=np.complex64)
        self._decim_tail = np.zeros(0, dtype=np.complex64)
        if changed:
            self._reset_spectrum_filters()
        if self._initialised and self._params is not None:
            rx = self._params.contents.rxChannelA.contents
            rx.tunerParams.rfFreq.rfHz = float(freq)
            # SDRplay API updates are applied on the service thread; the
            # callback's reset flag flushes any old-frequency samples.
            self._update(_UPDATE_TUNER_FRF, strict=True)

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
        if self._initialised and self._params is not None:
            self._gain_fields()
            self._update(_UPDATE_TUNER_GR, strict=False)
            self._update(_UPDATE_CTRL_AGC, strict=False)
        self._reset_spectrum_filters()
        return True

    async def set_sample_rate(self, hz: int) -> bool:
        hz = int(hz)
        if hz < SDRPLAY_MIN_RATE or hz > SDRPLAY_MAX_RATE:
            return False
        if hz == self.sample_rate and self.info.sample_rate == hz:
            return True
        old = self.sample_rate
        self.sample_rate = hz
        self._block_samples = self._calc_block_samples(hz)
        self._block = self._block_samples * 2
        if self._initialised and self._params is not None:
            dp = self._params.contents.devParams.contents
            rx = self._params.contents.rxChannelA.contents
            dp.fsFreq.fsHz = float(hz)
            rx.tunerParams.bwType = self._bw_for_rate(hz)
            ok = self._update(_UPDATE_DEV_FS, strict=False)
            if ok:
                self._update(_UPDATE_TUNER_BW_TYPE, strict=False)
            if not ok:
                # Some RSP/API combinations require a re-init for a new rate.
                self.sample_rate = old
                self._block_samples = self._calc_block_samples(old)
                self._block = self._block_samples * 2
                dp.fsFreq.fsHz = float(old)
                self._update(_UPDATE_DEV_FS, strict=False)
                return False
            self._reset_stream_state()
        self.info.sample_rate = hz
        self._filter_cache.clear()
        return True
