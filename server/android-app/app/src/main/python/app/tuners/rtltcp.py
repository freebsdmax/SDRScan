# SPDX-License-Identifier: GPL-3.0-or-later
"""RTL-SDR backend speaking the rtl_tcp protocol.

rtl_tcp streams raw 8-bit IQ over TCP; demodulation happens here with numpy,
so no native rtl-sdr bindings are needed on the host.  This is what makes the
same server code run on Windows, Linux and Android (Termux + rtl_tcp).
"""
from __future__ import annotations

import asyncio
import contextlib
import ctypes
import logging
import math
import os
import struct
import sys
import time
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

import numpy as np

from .. import config
from ..models import SdrInfo
from .base import (
    parse_option_bool,
    parse_option_int,
    DEFAULT_BANDWIDTHS,
    run_dsp_thread,
    DIGITAL_MODES,
    SPECTRUM_BINS,
    SPECTRUM_HI_DB,
    SPECTRUM_LO_DB,
    AudioChunk,
    SdrDevice,
)

log = logging.getLogger(__name__)

_FAST_DSP: ctypes.CDLL | None = None
_FAST_DSP_READY = False
_DSP_POOL: ThreadPoolExecutor | None = None


def _available_cpu_count() -> int:
    """Number of CPU cores this process may actually run on."""
    try:
        return max(1, len(os.sched_getaffinity(0)))
    except (AttributeError, OSError):
        pass
    try:
        return max(1, int(os.cpu_count() or 1))
    except (TypeError, ValueError):
        return 1


_DSP_WORKERS = _available_cpu_count()


def _dsp_pool() -> ThreadPoolExecutor:
    global _DSP_POOL
    if _DSP_POOL is None:
        _DSP_POOL = ThreadPoolExecutor(
            max_workers=_DSP_WORKERS, thread_name_prefix="sdr-dsp"
        )
    return _DSP_POOL


_DSP_MIN_CHUNK_TOTAL = 4096
_DSP_MIN_CHUNK_SAMPLES = 256


def _dsp_ranges(total: int) -> list[tuple[int, int]]:
    """Split an output range into cache-sized chunks for every CPU core."""
    if total < _DSP_MIN_CHUNK_TOTAL:
        return [(0, total)] if total > 0 else []
    parts = min(_DSP_WORKERS, max(1, total // _DSP_MIN_CHUNK_SAMPLES))
    if parts <= 1:
        return [(0, total)]
    bounds = [(total * i) // parts for i in range(parts + 1)]
    return [
        (bounds[i], bounds[i + 1])
        for i in range(parts)
        if bounds[i + 1] > bounds[i]
    ]


def _run_dsp_chunks(total: int, call) -> None:
    """Run one FIR stage across all available CPU cores.

    The calling thread computes one chunk itself and submits the remaining
    chunks to the shared worker pool.  Both the ctypes C kernels and NumPy's
    convolve/correlate release the GIL, so the chunks really execute
    concurrently on separate cores; the output values are identical to a
    single whole-range call.
    """
    ranges = _dsp_ranges(total)
    if len(ranges) <= 1:
        if ranges:
            call(0, total)
        return
    pool = _dsp_pool()
    futures = [
        pool.submit(call, start, end - start)
        for start, end in ranges[:-1]
    ]
    start, end = ranges[-1]
    call(start, end - start)
    for future in futures:
        future.result()


def _dsp_library_candidates() -> list[str]:
    """Locate the optional native DSP library (Android / Windows desktop)."""
    out: list[str] = []
    env = os.environ.get("SDRSCAN_DSP_LIB", "").strip()
    if env:
        out.append(env)
    names = ("sdr_dsp.dll",) if os.name == "nt" else ("libsdr_dsp.so", "sdr_dsp.so")
    dirs: list[Path] = []
    try:
        if getattr(sys, "executable", ""):
            dirs.append(Path(sys.executable).resolve().parent)
        if sys.argv and sys.argv[0]:
            dirs.append(Path(sys.argv[0]).resolve().parent)
        dirs.append(Path.cwd())
        meipass = getattr(sys, "_MEIPASS", None)
        if meipass:
            dirs.append(Path(meipass))
        repo = Path(__file__).resolve().parents[4]
        dirs.append(repo / "vendor" / "windows-dsp")
        dirs.append(repo / "android-dsp")
        install_dir = Path(os.environ.get("SDRSCAN_HOME", "")) if os.environ.get("SDRSCAN_HOME") else None
        if install_dir:
            dirs.append(install_dir)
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
                out.append(str(candidate))
    return out


def _fast_dsp() -> ctypes.CDLL | None:
    """Optional native DSP kernels (Android APK / Windows desktop)."""
    global _FAST_DSP, _FAST_DSP_READY
    if _FAST_DSP_READY:
        return _FAST_DSP
    _FAST_DSP_READY = True
    paths = _dsp_library_candidates()
    if not paths:
        return None
    for path in paths:
        if not path or not os.path.isfile(path):
            continue
        try:
            lib = ctypes.CDLL(path)
            vp = ctypes.c_void_p
            lib.sdr_cu8_to_cf32.argtypes = [ctypes.c_char_p, ctypes.c_int, vp]
            lib.sdr_cu8_to_cf32.restype = None
            lib.sdr_fir_cf32.argtypes = [vp, ctypes.c_int, vp, ctypes.c_int, vp, ctypes.c_int]
            lib.sdr_fir_cf32.restype = None
            lib.sdr_fir_decimate_cf32.argtypes = [
                vp, ctypes.c_int, vp, ctypes.c_int, ctypes.c_int, vp, ctypes.c_int,
            ]
            lib.sdr_fir_decimate_cf32.restype = None
            lib.sdr_fir_f32.argtypes = [vp, ctypes.c_int, vp, ctypes.c_int, vp, ctypes.c_int]
            lib.sdr_fir_f32.restype = None
            lib.sdr_fir_f32_strided.argtypes = [
                vp, ctypes.c_int, vp, ctypes.c_int, ctypes.c_int, ctypes.c_int, ctypes.c_int, vp,
            ]
            lib.sdr_fir_f32_strided.restype = None
            lib.sdr_deemph_f32.argtypes = [vp, ctypes.c_int, ctypes.c_float, vp]
            lib.sdr_deemph_f32.restype = None
            lib.sdr_morph_open_f32.argtypes = [vp, ctypes.c_int, ctypes.c_int, vp]
            lib.sdr_morph_open_f32.restype = None
            try:
                lib.sdr_polyphase_decim_cf32.argtypes = [
                    vp, ctypes.c_int, vp, ctypes.c_int, ctypes.c_int,
                    ctypes.c_int, ctypes.c_int, vp, vp,
                ]
                lib.sdr_polyphase_decim_cf32.restype = None
                lib.sdr_mix_residual_cf32.argtypes = [
                    vp, ctypes.c_int, ctypes.c_double, ctypes.POINTER(ctypes.c_double),
                ]
                lib.sdr_mix_residual_cf32.restype = None
                lib.sdr_i16_to_cf32.argtypes = [vp, ctypes.c_int, ctypes.c_float, vp]
                lib.sdr_i16_to_cf32.restype = None
                lib.sdr_i16_to_cf32_dc.argtypes = [vp, ctypes.c_int, ctypes.c_float, vp]
                lib.sdr_i16_to_cf32_dc.restype = None
                lib.sdr_dc_block_cf32.argtypes = [vp, ctypes.c_int]
                lib.sdr_dc_block_cf32.restype = None
            except AttributeError:
                pass  # older native library: NumPy fast stages remain
            _FAST_DSP = lib
            log.info("native DSP library loaded: %s", path)
            return _FAST_DSP
        except Exception:  # noqa: BLE001
            log.debug("native DSP library unavailable at %s", path, exc_info=True)
    return None


def native_channel_parallel() -> bool:
    """True when the native DSP library can run channel threads in parallel."""
    lib = _fast_dsp()
    return lib is not None and getattr(lib, "sdr_polyphase_decim_cf32", None) is not None


def _dsp_ptr(arr: np.ndarray):
    return arr.ctypes.data_as(ctypes.c_void_p)


def parse_cu8_iq(raw: bytes) -> np.ndarray:
    """Convert interleaved cu8 IQ bytes to complex64 (native C when present)."""
    n_samples = len(raw) // 2
    lib = _fast_dsp()
    if lib is not None:
        a = np.empty(n_samples * 2, dtype=np.float32)
        lib.sdr_cu8_to_cf32(
            ctypes.c_char_p(raw[: n_samples * 2]), n_samples, _dsp_ptr(a)
        )
        return a.view(np.complex64)
    a = np.frombuffer(raw, dtype=np.uint8).astype(np.float32)
    a = (a - 127.5) / 127.5
    return a[0::2] + 1j * a[1::2]


OUT_SR = 16000
DEMOD_SR = 240_000            # the demodulator always works at this IQ rate
WFM_DEVIATION = 75_000.0      # broadcast FM deviation, Hz
DEEMPH_TAU = 50e-6            # 50 us de-emphasis (Europe/Ukraine)

# rtl_tcp sends the tuner type in its 12-byte greeting (librtlsdr enum).
_TUNERS: dict[int, tuple[str, int]] = {
    1: ("E4000", 2_400_000),
    2: ("FC0012", 1_200_000),
    3: ("FC0013", 1_200_000),
    4: ("FC2580", 1_200_000),
    5: ("R820T", 3_200_000),
    6: ("R828D", 3_200_000),
}
_MAX_SAMPLE_RATE = 3_200_000
_DECIM_TAPS_PER_PHASE = 56    # anti-alias decimator: R * 56 taps total

_SPECTRUM_SEGMENTS = 8        # Welch averaging: up to 8 segments per block
_SPECTRUM_WINDOWS: dict[int, tuple[np.ndarray, float]] = {}
_FIR_TAPS = 257               # channel filter length (Odd -> linear phase)

# High sample rates (Fobos SDR 8..64 MS/s) use a cascade of short polyphase
# decimators instead of one long filter.  A single full-rate filter with a
# narrow transition needs ~50 multiplies per input sample, which cannot keep
# up with 50 MS/s in numpy; two wide-transition stages followed by a relaxed
# final stage need only ~5-8 MAC/input and still give >65 dB alias rejection.
_FAST_DECIM_MIN_SR = 4_000_000
_FAST_DECIM_STOP_DB = 70.0
_FAST_DECIM_FC = 105_000.0


def _fast_stage_tpp(sr_in: float, factor: int, fc: float) -> int | None:
    """Estimate polyphase taps/phase for one Kaiser low-pass decimation stage."""
    sr_out = sr_in / factor
    if sr_out <= 2.0 * fc * 1.001:
        return None
    df_norm = (1.0 - 2.0 * fc / sr_out) / factor
    est = (_FAST_DECIM_STOP_DB - 8.0) / (2.285 * 2.0 * math.pi * df_norm) + 1.0
    tpp = max(1, int(math.ceil(est / factor)))
    return tpp


def _design_fast_stage(sr_in: float, factor: int, fc: float) -> tuple[np.ndarray, int, int]:
    tpp = _fast_stage_tpp(sr_in, factor, fc)
    if tpp is None:
        raise ValueError("decimation stage passband does not fit output Nyquist")
    length = factor * tpp
    sr_out = sr_in / factor
    beta = 0.1102 * (_FAST_DECIM_STOP_DB - 8.7)
    n = np.arange(length, dtype=np.float64) - (length - 1) / 2.0
    cutoff = sr_out / 2.0
    h = 2.0 * cutoff / sr_in * np.sinc(2.0 * cutoff / sr_in * n) * np.kaiser(length, beta)
    h = (h / h.sum()).astype(np.float32)
    return h, tpp, length


def _split_fast_decim(sr: float, ratio: int, fc: float) -> list[tuple[int, np.ndarray, int, int]]:
    """Pick one or two decimation stages for ratio, minimising MAC/input."""
    divisors = [a for a in range(1, ratio + 1) if ratio % a == 0]
    best: tuple[float, int, int] | None = None
    for a1 in divisors:
        a2 = ratio // a1
        t1 = _fast_stage_tpp(sr, a1, fc)
        if t1 is None:
            continue
        if a2 == 1:
            total = float(t1)
        else:
            t2 = _fast_stage_tpp(sr / a1, a2, fc)
            if t2 is None:
                continue
            total = float(t1) + float(t2) / float(a1)
        if best is None or total < best[0]:
            best = (total, a1, a2)
    if best is None:
        a1 = ratio
        a2 = 1
    else:
        _, a1, a2 = best
    stages: list[tuple[int, np.ndarray, int, int]] = []
    h1, tpp1, len1 = _design_fast_stage(sr, a1, fc)
    stages.append((a1, h1, tpp1, len1))
    if a2 > 1:
        h2, tpp2, len2 = _design_fast_stage(sr / a1, a2, fc)
        stages.append((a2, h2, tpp2, len2))
    return stages


class _FastDecimStage:
    """Streaming polyphase decimator stage using BLAS block FIR.

    Output sample m is the causal low-pass filtered input at sample index
    m*factor.  Blocks of ``factor`` samples turn the convolution into a few
    matrix-vector products per chunk, which numpy runs through BLAS and is
    an order of magnitude faster than per-phase convolutions at 50 MS/s.
    """

    def __init__(
        self, sr_in: float, factor: int, fc: float, shift_hz: float = 0.0
    ) -> None:
        self.factor = int(factor)
        self.sr_in = float(sr_in)
        self.shift_hz = float(shift_hz or 0.0)
        self.h, self.tpp, self.length = _design_fast_stage(self.sr_in, self.factor, fc)
        a = self.factor
        tpp = self.tpp
        coeffs = np.zeros((tpp + 1, a), dtype=np.complex64)
        h = self.h
        if self.shift_hz:
            # Shift the low-pass prototype to a complex band-pass centred on
            # the software VFO offset, so mixing happens inside the first
            # decimation stage instead of at full sample rate.
            k = np.arange(self.length, dtype=np.float64)
            h = (h.astype(np.float64) * np.exp(
                2j * np.pi * self.shift_hz * k / self.sr_in
            )).astype(np.complex64)
        coeffs[0, 0] = h[0]
        for lag in range(1, tpp + 1):
            if lag < tpp:
                coeffs[lag, 0] = h[lag * a]
            for q in range(1, a):
                coeffs[lag, q] = h[(a - q) + (lag - 1) * a]
        self._coeffs = coeffs
        self.tail = np.zeros(self.length, dtype=np.complex64)
        self.n_total = 0
        self._buf = np.zeros(0, dtype=np.complex64)

    def reset(self) -> None:
        self.tail.fill(0)
        self.n_total = 0

    def process(self, x: np.ndarray) -> np.ndarray:
        n = len(x)
        if n <= 0:
            return np.zeros(0, dtype=np.complex64)
        a = self.factor
        tpp = self.tpp
        length = self.length
        prev = self.n_total
        m0 = (prev + a - 1) // a
        m1 = (prev + n - 1) // a
        count = m1 - m0 + 1
        lib = _fast_dsp()
        native = (
            getattr(lib, "sdr_polyphase_decim_cf32", None)
            if lib is not None else None
        )
        if native is not None:
            # C polyphase decimator: ctypes releases the GIL for this call,
            # so multiple channel threads truly execute on separate cores.
            if x.dtype != np.complex64 or not x.flags.c_contiguous:
                x = np.ascontiguousarray(x, dtype=np.complex64)
            out = np.empty(max(0, count), dtype=np.complex64)
            rel = m0 * a - prev
            native(
                _dsp_ptr(x), n, _dsp_ptr(self._coeffs), a, tpp,
                int(rel), int(max(0, count)),
                _dsp_ptr(self.tail), _dsp_ptr(out),
            )
            self.n_total = prev + n
            return out if count > 0 else np.zeros(0, dtype=np.complex64)
        if count <= 0:
            self._update_tail(x)
            self.n_total += n
            return np.zeros(0, dtype=np.complex64)
        rel = (m0 - tpp) * a - (prev - length)
        need = (m1 + 1) * a - prev + length
        if len(self._buf) < need:
            self._buf = np.zeros(max(need, int(need * 1.15)), dtype=np.complex64)
        buf = self._buf[:need]
        buf[:length] = self.tail
        buf[length:length + n] = x
        if need > length + n:
            buf[length + n:].fill(0)
        mat = buf[rel:rel + (count + tpp) * a].reshape(count + tpp, a)
        y = np.zeros(count, dtype=np.complex64)
        for lag in range(tpp + 1):
            y += mat[tpp - lag:tpp - lag + count] @ self._coeffs[lag]
        self._update_tail(x)
        self.n_total += n
        return y

    def _update_tail(self, x: np.ndarray) -> None:
        length = self.length
        n = len(x)
        if n >= length:
            self.tail[:] = x[-length:]
        else:
            self.tail[:-n] = self.tail[n:].copy()
            self.tail[-n:] = x


def _spectrum_window(n: int) -> tuple[np.ndarray, float]:
    cached = _SPECTRUM_WINDOWS.get(n)
    if cached is None:
        window = np.hanning(n).astype(np.float32)
        cached = (window, float(np.mean(window)) or 0.5)
        _SPECTRUM_WINDOWS[n] = cached
    return cached


def _window_values(name: str, n: int) -> np.ndarray:
    """Window function for FIR design (SDR#-style window presets)."""
    if n <= 1:
        return np.ones(max(1, n), dtype=np.float64)
    name = str(name or "blackman-harris-4").strip().lower()
    if name == "none":
        return np.ones(n, dtype=np.float64)
    k = np.arange(n, dtype=np.float64)
    x = 2.0 * math.pi * k / float(n - 1)
    if name == "hamming":
        return 0.54 - 0.46 * np.cos(x)
    if name == "hann":
        return 0.5 - 0.5 * np.cos(x)
    if name == "blackman":
        return 0.42 - 0.5 * np.cos(x) + 0.08 * np.cos(2.0 * x)
    if name == "blackman-harris-7":
        # 7-term Blackman-Harris (very high sidelobe attenuation).
        coeffs = (
            0.27105140069342, 0.43329793923448, 0.21812299954311,
            0.06592544638803, 0.01081174209837, 0.00077658482522,
            0.00001388721735,
        )
        w = np.full(n, coeffs[0], dtype=np.float64)
        for i, c in enumerate(coeffs[1:], start=1):
            w += (-c if i % 2 else c) * np.cos(i * x)
        return w
    # 4-term Blackman-Harris (default, -92 dB sidelobes, SDR# BH4).
    return (
        0.35875
        - 0.48829 * np.cos(x)
        + 0.14128 * np.cos(2.0 * x)
        - 0.01168 * np.cos(3.0 * x)
    )


def _rolling_min(values: np.ndarray, window: int) -> np.ndarray:
    pad = window // 2
    padded = np.pad(values, (pad, pad), mode="edge")
    return np.lib.stride_tricks.sliding_window_view(padded, window).min(axis=1)


def _rolling_max(values: np.ndarray, window: int) -> np.ndarray:
    pad = window // 2
    padded = np.pad(values, (pad, pad), mode="edge")
    return np.lib.stride_tricks.sliding_window_view(padded, window).max(axis=1)


def _flatten_baseline(db: np.ndarray) -> np.ndarray:
    """Smooth noise baseline under peaks: morphological opening.

    A window of ~1/8 of the panorama ignores any signal narrower than that
    (a 12.5 kHz channel is ~0.5 % of a 2.4 MHz span) while following tuner
    slope and ripple.  It is stateless, so steady signals are never absorbed
    into the noise profile.
    """
    n = len(db)
    if n < 8:
        return db.copy()
    window = max(5, (n // 8) | 1)
    window = min(window, n if n % 2 == 1 else n - 1)
    if window < 3:
        return db.copy()
    lib = _fast_dsp()
    if lib is not None and n <= 4096:
        src = np.ascontiguousarray(db, dtype=np.float32)
        out = np.empty(n, dtype=np.float32)
        lib.sdr_morph_open_f32(_dsp_ptr(src), n, window, _dsp_ptr(out))
        return out
    low = _rolling_min(db, window)
    return _rolling_max(low, window)


class RtltcpDevice(SdrDevice):
    # rtl_tcp command ids
    CMD_SET_FREQ = 0x01
    CMD_SET_SAMPLE_RATE = 0x02
    CMD_SET_GAIN_MODE = 0x03
    CMD_SET_GAIN = 0x04
    CMD_SET_PPM = 0x05
    CMD_SET_AGC_MODE = 0x08
    CMD_SET_DIRECT_SAMPLING = 0x09
    CMD_SET_OFFSET_TUNING = 0x0A
    CMD_SET_BIAS_TEE = 0x0E

    def __init__(
        self,
        host: str,
        port: int,
        dev_id: str = "rtl0",
        sample_rate: int = 240_000,
        gain: int | None = None,
        ppm: int = 0,
    ) -> None:
        self.host = host
        self.port = port
        self.sample_rate = sample_rate
        self.gain = gain
        self.ppm = int(ppm or 0)
        self._bias_tee = False
        self._offset_tuning = False
        self._direct_sampling = 0
        self._digital_agc = False
        self.info = SdrInfo(
            id=dev_id,
            name=f"RTL-SDR @ {host}:{port}",
            driver="rtltcp",
            min_freq=24_000_000,
            max_freq=1_766_000_000,
            sample_rate=sample_rate,
            gain_db=round(gain / 10.0, 1) if gain is not None else None,
        )
        self._reader: asyncio.StreamReader | None = None
        self._writer: asyncio.StreamWriter | None = None
        self._mode = "nfm"
        self._freq = 0
        self._deemph = 0.0
        self._decim = max(1, round(DEMOD_SR / OUT_SR))
        # ~68 ms of IQ per block, so the audio/spectrum frame rate stays ~14.6/s
        # no matter which sample rate the dongle runs at.
        self._block = self._block_bytes(sample_rate)
        self.spectrum_bins = SPECTRUM_BINS
        # None -> use DEFAULT_BANDWIDTHS[mode]; set from the client.
        self.bandwidth_hz: int | None = None
        # Multi-SDR work mode: "full" (audio + spectrum), "spectrum"
        # (spectrum/PSD only; no demodulation) or "skip" (no DSP at all).
        self._compute_mode = "full"
        # Channel/IF FIR settings: window preset, order (0 = auto:
        # WFM 250, others 1000 — like SDR# Radio filter defaults) and the
        # post-demod audio low-pass ("Filter Audio").
        self.filter_window = "blackman-harris-4"
        self.filter_order = 0
        self.filter_audio = True
        self._iq_tail = np.zeros(0, dtype=np.complex64)
        self._filter_cache: dict[tuple[int, int, int, str], np.ndarray] = {}
        self._audio_tail = np.zeros(0, dtype=np.float32)
        self._audio_filter_cache: dict[tuple[int, int], np.ndarray] = {}
        self._decim_tail = np.zeros(0, dtype=np.complex64)
        self._base_tail = np.zeros(0, dtype=np.float32)
        self._decim_cache: dict[int, list[np.ndarray]] = {}
        self._decim_fast: dict[int, tuple[np.ndarray, int]] = {}
        self._fast_decim_stages: list[_FastDecimStage] = []
        self._fast_decim_key: tuple[float, int, float] | None = None
        self._fast_decim_tail_marker = self._decim_tail
        self.max_sample_rate = min(_MAX_SAMPLE_RATE, max(sample_rate, _MAX_SAMPLE_RATE))
        self.tuner_name = ""
        self._offset_hz = 0.0
        self._mix_phase = 0.0
        # Input IQ scale hooks used by the Fobos backend: its raw converter
        # leaves samples centred but unnormalised (+-8192) so conversion needs
        # one subtract pass; the decimator output is normalised afterwards and
        # the spectrum PSD is scaled by _spectrum_power_scale.
        self._input_iq_scale = 1.0
        self._spectrum_power_scale = 1.0
        self._spectrum_emit_every = 1
        self._spectrum_chunk_index = 0
        self._last_noise_db: float | None = None
        self._mix_rot: np.ndarray | None = None
        self._mix_key: tuple[float, float, int] | None = None
        self._mix_rot_phase = 0.0
        self._mix_rot_age = 0
        self._mix_out: np.ndarray | None = None
        # Waterfall processing (shared, saved settings via the scan engine).
        self.waterfall_avg = 2
        self.waterfall_flatten = False
        self._noise_profile: np.ndarray | None = None
        self._avg_psd: np.ndarray | None = None
        # Set by automatic discovery: restarts this receiver's rtl_tcp process
        # when the stream or USB handle gets stuck.
        self.restart_source = None

    def notify_failure(self) -> None:
        callback = self.restart_source
        if callable(callback):
            with contextlib.suppress(Exception):
                callback()

    @staticmethod
    def _block_bytes(sample_rate: int) -> int:
        # bytes = samples * 2 (I/Q 8-bit), even number, at least 32 KiB
        return max(32_768, int(round(sample_rate * 0.068)) * 2)

    # -- lifecycle ------------------------------------------------------
    async def open(self) -> None:
        if self._writer is not None and not self._writer.is_closing():
            return
        if self._writer is not None:
            await self.close()
        try:
            self._reader, self._writer = await asyncio.wait_for(
                asyncio.open_connection(self.host, self.port), timeout=3.0)
            # rtl_tcp can accept a TCP connection while its worker is dead and
            # never send the greeting; never block the reconnect loop forever.
            header = await asyncio.wait_for(self._reader.readexactly(12), timeout=1.5)
            if header[:4] != b"RTL0":
                raise RuntimeError(f"not an rtl_tcp server (header={header!r})")
            tuner_id = struct.unpack(">I", header[4:8])[0]
            name, max_rate = _TUNERS.get(tuner_id, ("", 1_200_000))
            self.tuner_name = name
            self.max_sample_rate = min(_MAX_SAMPLE_RATE, max_rate)
            self.info.tuner = name
            self.info.max_sample_rate = self.max_sample_rate
            await self._cmd(self.CMD_SET_SAMPLE_RATE, self.sample_rate)
            if self.gain is not None:
                await self._cmd(self.CMD_SET_GAIN_MODE, 1)
                await self._cmd(self.CMD_SET_GAIN, self.gain)
            else:
                await self._cmd(self.CMD_SET_GAIN_MODE, 0)
            await self._cmd(self.CMD_SET_PPM, int(self.ppm))
            await self._cmd(self.CMD_SET_BIAS_TEE, 1 if self._bias_tee else 0)
            await self._cmd(self.CMD_SET_OFFSET_TUNING, 1 if self._offset_tuning else 0)
            await self._cmd(self.CMD_SET_DIRECT_SAMPLING, int(self._direct_sampling))
            await self._cmd(self.CMD_SET_AGC_MODE, 1 if self._digital_agc else 0)
            await asyncio.sleep(0.05)
            self.info.connected = True
        except BaseException:
            # Also clean up on asyncio cancellation/timeout: otherwise a
            # half-open connection would make the next open() return early
            # and leave the receiver toggling 'waiting for connection'.
            with contextlib.suppress(Exception):
                await self.close()
            raise

    async def close(self) -> None:
        writer, self._writer = self._writer, None
        self._reader = None
        # A fresh rtl_tcp connection starts at its own default frequency; make
        # sure the next tune() actually sends SET_FREQ again.
        self._freq = 0
        self._offset_hz = 0.0
        self._mix_phase = 0.0
        self._iq_tail = np.zeros(0, dtype=np.complex64)
        self._decim_tail = np.zeros(0, dtype=np.complex64)
        self._mix_phase = 0.0
        self._reset_spectrum_filters()
        if writer is not None:
            writer.close()
            try:
                await asyncio.wait_for(writer.wait_closed(), timeout=1.0)
            except Exception:  # noqa: BLE001
                pass
        self.info.connected = False

    async def _cmd(self, cmd: int, param: int) -> None:
        if self._writer is None:
            raise RuntimeError("device is not open")
        self._writer.write(struct.pack(">BI", cmd, param & 0xFFFFFFFF))
        await asyncio.wait_for(self._writer.drain(), timeout=2.0)

    # -- tuning ---------------------------------------------------------
    async def tune(self, freq: int, mode: str) -> None:
        if mode != self._mode:
            self._deemph = 0.0
            self._base_tail = np.zeros(0, dtype=np.float32)
            self._mode = mode
        changed = freq != self._freq or not self._freq
        if not changed and self._offset_hz == 0.0:
            return
        self._freq = freq
        self._offset_hz = 0.0
        self._mix_phase = 0.0
        self._iq_tail = np.zeros(0, dtype=np.complex64)
        self._decim_tail = np.zeros(0, dtype=np.complex64)
        if changed:
            self._reset_spectrum_filters()
            await self._cmd(self.CMD_SET_FREQ, freq)

    # -- waterfall / channel settings ----------------------------------
    def _reset_spectrum_filters(self) -> None:
        self._noise_profile = None
        self._avg_psd = None

    def set_waterfall_config(self, avg: int | None = None, flatten: bool | None = None) -> None:
        """Temporal averaging frames (1..12) and per-bin noise-floor flattening."""
        changed = False
        if avg is not None:
            try:
                value = max(1, min(12, int(avg)))
            except (TypeError, ValueError):
                value = None
            if value is not None and value != self.waterfall_avg:
                self.waterfall_avg = value
                changed = True
        if flatten is not None:
            value = bool(flatten)
            if value != self.waterfall_flatten:
                self.waterfall_flatten = value
                changed = True
        if changed:
            self._reset_spectrum_filters()

    def set_spectrum_bins(self, bins: int) -> None:
        bins = int(bins)
        if 128 <= bins <= 4096 and (bins & (bins - 1)) == 0:
            if bins != self.spectrum_bins:
                self.spectrum_bins = bins
                self._reset_spectrum_filters()

    def set_spectrum_fps(self, fps) -> bool:
        """Pace waterfall rows: auto or a fixed frame-rate preset."""
        text = str(fps if fps is not None else "").strip().lower()
        if text in ("", "auto", "0", "none", "off"):
            self._spectrum_min_interval = float(
                getattr(self, "_spectrum_auto_min_interval", 0.0) or 0.0
            )
            return True
        try:
            value = float(text.replace(",", "."))
        except (TypeError, ValueError):
            return False
        if not math.isfinite(value) or value <= 0:
            return False
        value = max(1.0, min(60.0, value))
        # Aim slightly below the requested period so the gate lands on the
        # intended chunk boundary (15->64 ms, 20->48 ms, 30->32 ms).
        self._spectrum_min_interval = max(0.010, 1.0 / value - 0.006)
        return True

    def set_bandwidth(self, hz: int | None) -> None:
        if hz is None:
            self.bandwidth_hz = None
            self._iq_tail = np.zeros(0, dtype=np.complex64)
            return
        hz = int(hz)
        if 500 <= hz <= 250_000:
            self.bandwidth_hz = hz
            self._iq_tail = np.zeros(0, dtype=np.complex64)

    async def set_gain(self, db: float | None) -> bool:
        """Set RF gain in dB (or None for automatic gain)."""
        if db is None:
            tenths = None
        else:
            try:
                value = float(db)
            except (TypeError, ValueError):
                return False
            if not math.isfinite(value):
                return False
            value = max(0.0, min(50.0, value))
            tenths = int(round(value * 10.0))
        self.gain = tenths
        self.info.gain_db = round(tenths / 10.0, 1) if tenths is not None else None
        if self._writer is None:
            return True
        if tenths is None:
            await self._cmd(self.CMD_SET_GAIN_MODE, 0)
        else:
            await self._cmd(self.CMD_SET_GAIN_MODE, 1)
            await self._cmd(self.CMD_SET_GAIN, tenths)
        # A gain change shifts the whole panorama; restart the tracked floor.
        self._reset_spectrum_filters()
        return True

    def hardware_options(self) -> dict:
        return {
            "ppm": int(self.ppm),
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
            if self._writer is not None:
                await self._cmd(self.CMD_SET_PPM, parsed)
            self.ppm = parsed
            return True
        if key in ("bias_tee", "offset_tuning", "digital_agc"):
            parsed = parse_option_bool(value)
            if parsed is None:
                return False
            attr = f"_{key}"
            if self._writer is not None:
                command = {
                    "bias_tee": self.CMD_SET_BIAS_TEE,
                    "offset_tuning": self.CMD_SET_OFFSET_TUNING,
                    "digital_agc": self.CMD_SET_AGC_MODE,
                }[key]
                await self._cmd(command, 1 if parsed else 0)
            setattr(self, attr, parsed)
            return True
        if key == "direct_sampling":
            parsed = parse_option_int(value, 0, 2)
            if parsed is None:
                return False
            if self._writer is not None:
                await self._cmd(self.CMD_SET_DIRECT_SAMPLING, parsed)
            self._direct_sampling = parsed
            return True
        return False

    async def set_sample_rate(self, hz: int) -> bool:
        """Change the dongle IQ rate (waterfall width), e.g. 2.4 MS/s -> +-1.2 MHz."""
        hz = int(hz)
        if hz < 240_000 or hz > int(getattr(self.info, "max_sample_rate", _MAX_SAMPLE_RATE) or _MAX_SAMPLE_RATE):
            return False
        await self._cmd(self.CMD_SET_SAMPLE_RATE, hz)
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
        await asyncio.sleep(0.03)
        return True

    def set_offset(self, hz: float) -> bool:
        """Software VFO offset (Hz) relative to the hardware centre frequency."""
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

    async def skip(self) -> None:
        """Read and discard one IQ block (keeps the stream fresh while idle)."""
        if self._reader is None:
            raise RuntimeError("device is not open")
        await self._reader.readexactly(self._block)

    async def drain(self, quiet: float = 0.02, budget: float = 0.08) -> int:
        """Drop stale IQ that piled up while nobody was reading the stream.

        rtl_tcp streams continuously, so the drain is bounded by a short time
        budget; waiting for a "quiet" socket would stall every retune for the
        whole budget (which made panning/step tuning feel frozen).
        """
        reader = self._reader
        if reader is None:
            return 0
        discarded = 0
        buf = getattr(reader, "_buffer", None)
        if buf:
            discarded += len(buf)
            try:
                buf.clear()
            except Exception:  # noqa: BLE001
                pass
        deadline = time.monotonic() + budget
        while time.monotonic() < deadline:
            try:
                data = await asyncio.wait_for(reader.read(65536), timeout=quiet)
            except asyncio.TimeoutError:
                break
            except Exception:  # noqa: BLE001
                break
            if not data:
                break
            discarded += len(data)
        if discarded:
            self._iq_tail = np.zeros(0, dtype=np.complex64)
            self._decim_tail = np.zeros(0, dtype=np.complex64)
            self._mix_phase = 0.0
        return discarded

    def _effective_bandwidth(self) -> int:
        if self.bandwidth_hz:
            return self.bandwidth_hz
        return int(DEFAULT_BANDWIDTHS.get(self._mode, 12_500))

    def set_channel_filter(
        self,
        window: object = None,
        order: object = None,
        audio: object = None,
    ) -> bool:
        """Select channel FIR window/order and optional audio low-pass."""
        changed = False
        if window is not None:
            value = config.normalize_filter_window(window)
            if value != self.filter_window:
                self.filter_window = value
                changed = True
        if order is not None:
            try:
                value_order = config.normalize_filter_order(order)
            except Exception:  # noqa: BLE001
                value_order = self.filter_order
            if value_order != self.filter_order:
                self.filter_order = value_order
                changed = True
        if audio is not None:
            value_audio = bool(audio)
            if value_audio != self.filter_audio:
                self.filter_audio = value_audio
                changed = True
        if changed:
            self._filter_cache.clear()
            self._audio_filter_cache.clear()
            self._iq_tail = np.zeros(0, dtype=np.complex64)
            self._audio_tail = np.zeros(0, dtype=np.float32)
            self._base_tail = np.zeros(0, dtype=np.float32)
        return True

    def set_compute_mode(self, mode: str) -> None:
        """Select how much DSP this receiver runs while it is not the VFO."""
        value = str(mode or "full").strip().lower()
        if value not in ("full", "spectrum", "skip"):
            value = "full"
        if value == getattr(self, "_compute_mode", "full"):
            return
        self._compute_mode = value
        if value == "full":
            # Audio/filter state was idle while this receiver only fed the
            # panorama; start its demodulator cleanly when it becomes the VFO.
            self._iq_tail = np.zeros(0, dtype=np.complex64)
            self._decim_tail = np.zeros(0, dtype=np.complex64)
            self._base_tail = np.zeros(0, dtype=np.float32)
            self._audio_tail = np.zeros(0, dtype=np.float32)
            self._mix_phase = 0.0

    def _effective_filter_order(self) -> int:
        try:
            order = int(self.filter_order or 0)
        except (TypeError, ValueError):
            order = 0
        if order <= 0:
            order = 250 if self._mode == "wfm" else 1000
        return max(31, min(4096, order))

    def _filter_taps(self, cutoff_hz: float, rate: float) -> np.ndarray:
        cutoff = max(500.0, min(float(cutoff_hz), rate * 0.45))
        order = self._effective_filter_order()
        window = str(self.filter_window or "blackman-harris-4")
        key = (int(round(cutoff / 50.0)), int(round(rate)), order, window)
        taps = self._filter_cache.get(key)
        if taps is None:
            fc = key[0] * 50.0 / rate
            n = np.arange(order, dtype=np.float64) - (order - 1) / 2.0
            w = _window_values(window, order)
            taps = 2.0 * fc * np.sinc(2.0 * fc * n) * w
            taps = (taps / max(float(taps.sum()), 1e-12)).astype(np.float32)
            if len(self._filter_cache) > 64:
                self._filter_cache.clear()
            self._filter_cache[key] = taps
        return taps

    def _audio_filter_taps(self, cutoff_hz: float, rate: float) -> np.ndarray:
        cutoff = max(300.0, min(float(cutoff_hz), rate * 0.45))
        key = (int(round(cutoff / 50.0)), int(round(rate)))
        taps = self._audio_filter_cache.get(key)
        if taps is None:
            fc = key[0] * 50.0 / rate
            order = 1024
            n = np.arange(order, dtype=np.float64) - (order - 1) / 2.0
            w = _window_values("blackman-harris-4", order)
            taps = 2.0 * fc * np.sinc(2.0 * fc * n) * w
            taps = (taps / max(float(taps.sum()), 1e-12)).astype(np.float32)
            if len(self._audio_filter_cache) > 32:
                self._audio_filter_cache.clear()
            self._audio_filter_cache[key] = taps
        return taps

    def _filter_audio_lowpass(self, base: np.ndarray, rate: float) -> np.ndarray:
        """Anti-alias/audio low-pass before decimation to 16 kHz output."""
        if not self.filter_audio or not len(base):
            return base
        # Keep the pass-band inside the mode channel: WFM ~7.2 kHz (16 kHz
        # output Nyquist), NFM/AM narrower, voice modes >= 2.7 kHz.
        cutoff = min(7200.0, max(2700.0, self._effective_bandwidth() * 0.45))
        taps = self._audio_filter_taps(cutoff, rate)
        tail_len = len(taps) - 1
        tail = self._audio_tail
        if len(tail) != tail_len:
            tail = np.zeros(tail_len, dtype=np.float32)
        buf = np.concatenate((tail, base.astype(np.float32, copy=False)))
        self._audio_tail = buf[-tail_len:].copy()
        lib = _fast_dsp()
        if lib is not None:
            out = np.empty(len(base), dtype=np.float32)
            taps_rev = np.ascontiguousarray(taps[::-1])
            lib.sdr_fir_f32(
                _dsp_ptr(buf), len(buf), _dsp_ptr(taps_rev), len(taps),
                _dsp_ptr(out), len(out),
            )
            return out
        return np.convolve(buf, taps, mode="valid").astype(np.float32)

    def _audio_filter_decimate_fast(
        self, base: np.ndarray, rate: float, decim: int, lib: ctypes.CDLL
    ) -> np.ndarray:
        """Fused audio low-pass + downsample: evaluate the FIR only at the
        kept 16 kHz output positions instead of all 240 kHz samples."""
        cutoff = min(7200.0, max(2700.0, self._effective_bandwidth() * 0.45))
        taps = self._audio_filter_taps(cutoff, rate)
        tail_len = len(taps) - 1
        prev_tail = self._audio_tail
        if len(prev_tail) != tail_len:
            prev_tail = np.zeros(tail_len, dtype=np.float32)
        base_f = base.astype(np.float32, copy=False)
        buf = np.concatenate((prev_tail, base_f))
        self._audio_tail = buf[-tail_len:].copy()
        taps_rev = np.ascontiguousarray(taps[::-1])
        m = len(base_f)
        prev_left = self._base_tail
        r = len(prev_left)
        total = r + m
        n = total // decim
        out = np.empty(max(0, n), dtype=np.float32)
        if n > 0:
            if r > 0:
                out[0] = prev_left[0]
                sel_count = n - 1
                if sel_count > 0:
                    lib.sdr_fir_f32_strided(
                        _dsp_ptr(buf), len(buf), _dsp_ptr(taps_rev), len(taps),
                        decim - r, decim, sel_count, _dsp_ptr(out[1:]),
                    )
            else:
                lib.sdr_fir_f32_strided(
                    _dsp_ptr(buf), len(buf), _dsp_ptr(taps_rev), len(taps),
                    0, decim, n, _dsp_ptr(out),
                )
        remainder = total - n * decim
        if remainder > 0:
            leftover = np.empty(remainder, dtype=np.float32)
            lib.sdr_fir_f32_strided(
                _dsp_ptr(buf), len(buf), _dsp_ptr(taps_rev), len(taps),
                m - remainder, 1, remainder, _dsp_ptr(leftover),
            )
            self._base_tail = leftover
        else:
            self._base_tail = np.zeros(0, dtype=np.float32)
        return out

    def _filter_iq(self, iq: np.ndarray, rate: float) -> np.ndarray:
        """Channel (IF) low-pass around the tuned frequency, stateful."""
        bandwidth = self._effective_bandwidth()
        cutoff = bandwidth / 2.0
        if cutoff >= rate * 0.44:
            return iq
        taps = self._filter_taps(cutoff, rate)
        tail = self._iq_tail
        if len(tail) != len(taps) - 1:
            tail = np.zeros(len(taps) - 1, dtype=np.complex64)
        buf = np.concatenate([tail, iq.astype(np.complex64, copy=False)])
        self._iq_tail = buf[-(len(taps) - 1):].copy()
        lib = _fast_dsp()
        if lib is not None:
            out = np.empty(len(iq), dtype=np.complex64)
            taps_rev = np.ascontiguousarray(taps[::-1])
            # Splitting a ~13 ms channel block into 12 tiny pool tasks costs
            # far more than it saves (AVX2 FIR: 0.13 ms whole, 0.7 ms split),
            # so only split really large buffers.
            if len(iq) >= 16384 and bool(getattr(self, "_dsp_chunk_split", True)):
                taps_len = len(taps)

                def run_chunk(offset: int, count: int) -> None:
                    lib.sdr_fir_cf32(
                        _dsp_ptr(buf[offset:]), len(buf) - offset,
                        _dsp_ptr(taps_rev), taps_len,
                        _dsp_ptr(out[offset:]), count,
                    )

                _run_dsp_chunks(len(iq), run_chunk)
            else:
                lib.sdr_fir_cf32(
                    _dsp_ptr(buf), len(buf), _dsp_ptr(taps_rev), len(taps),
                    _dsp_ptr(out), len(out),
                )
            return out
        if len(iq) >= 16384 and bool(getattr(self, "_dsp_chunk_split", True)):
            # NumPy convolve releases the GIL; run slices on all CPU cores.
            out = np.empty(len(iq), dtype=np.complex64)
            taps_len = len(taps)

            def run_numpy_chunk(offset: int, count: int) -> None:
                part = np.convolve(
                    buf[offset:offset + count + taps_len - 1], taps, mode="valid"
                )
                out[offset:offset + count] = part[:count]

            _run_dsp_chunks(len(iq), run_numpy_chunk)
            return out
        return np.convolve(buf, taps, mode="valid")

    def _decimate_iq(
        self,
        iq: np.ndarray,
        *,
        first_shift_hz: float = 0.0,
        first_stage_cb=None,
    ) -> tuple[np.ndarray, float]:
        """Polyphase anti-alias decimator: dongle rate -> ~240 kS/s demod rate."""
        sr = float(self.sample_rate)
        ratio = max(1, int(round(sr / DEMOD_SR)))
        # Prefer a ratio whose decimated rate is an exact multiple of the
        # 16 kHz audio rate (e.g. 3.2 MS/s -> 320 kHz, /20 = 16 kHz), so the
        # audio speed/pitch stays exact for non-240k-multiple rates.
        base_ratio = ratio
        best_ratio = None
        best_distance = None
        # First look close to the nominal 240 kS/s demod rate, then widen
        # the search so high-rate receivers (e.g. Fobos 8..64 MS/s) can
        # still land on a rate that is an exact multiple of 16 kHz audio.
        candidates = list(range(max(1, base_ratio - 3), base_ratio + 4))
        low_ratio = max(1, int(math.ceil(sr / 400_000.0)))
        high_ratio = int(math.floor(sr / 200_000.0))
        if high_ratio - low_ratio <= 256 and high_ratio >= low_ratio:
            near = set(candidates)
            for candidate in range(low_ratio, high_ratio + 1):
                if candidate not in near:
                    candidates.append(candidate)
        for candidate in candidates:
            work = sr / candidate
            if not (200_000.0 <= work <= 400_000.0):
                continue
            steps = round(work / OUT_SR)
            if steps < 1 or abs(work / steps - OUT_SR) >= 1e-3:
                continue
            distance = abs(candidate - base_ratio)
            # Nearby ratios win; for the widened search prefer a work rate
            # close to the 240 kS/s nominal demodulator rate.
            if candidate > base_ratio + 3 or candidate < base_ratio - 3:
                distance = 1_000.0 + abs(work - DEMOD_SR)
            if best_distance is None or distance < best_distance:
                best_distance = distance
                best_ratio = candidate
        if best_ratio is not None:
            ratio = best_ratio
        if ratio <= 1:
            return iq, sr

        if sr >= _FAST_DECIM_MIN_SR:
            fc = min(_FAST_DECIM_FC, (sr / ratio) * 0.45)
            tail_marker = self._decim_tail
            if self._fast_decim_tail_marker is not tail_marker:
                self._fast_decim_stages = []
                self._fast_decim_key = None
                self._fast_decim_tail_marker = tail_marker
            shift = float(first_shift_hz or 0.0)
            key = (float(sr), int(ratio), float(fc), shift)
            if self._fast_decim_key != key or not self._fast_decim_stages:
                stages: list[_FastDecimStage] = []
                stage_sr = float(sr)
                split = _split_fast_decim(sr, ratio, fc)
                for index, (factor, _h, _tpp, _length) in enumerate(split):
                    stages.append(
                        _FastDecimStage(
                            stage_sr, factor, fc,
                            shift_hz=shift if index == 0 else 0.0,
                        )
                    )
                    stage_sr /= factor
                self._fast_decim_stages = stages
                self._fast_decim_key = key
            out = iq
            for index, stage in enumerate(self._fast_decim_stages):
                out = stage.process(out)
                if index == 0 and first_stage_cb is not None:
                    out = first_stage_cb(out, sr / stage.factor)
            return out, sr / ratio

        phases = self._decim_cache.get(ratio)
        if phases is None:
            cutoff = min(105_000.0, (sr / ratio) * 0.45)
            fc = cutoff / sr
            length = ratio * _DECIM_TAPS_PER_PHASE
            n = np.arange(length) - (length - 1) / 2.0
            # Kaiser beta=9 with 56 taps/phase gives >95 dB stopband
            # attenuation from ~130 kHz (and ~-91 dB at 120 kHz) while
            # staying flat to 90 kHz and only -1 dB at the 100 kHz WFM edge.
            # Hamming (used before) stopped at only ~-60 dB, so a strong
            # local FM transmitter stayed audible under the noise floor on
            # every other VFO frequency after FM demodulation.
            h = 2.0 * fc * np.sinc(2.0 * fc * n) * np.kaiser(length, 9.0)
            h = (h / h.sum()).astype(np.float32)
            phases = [h[p::ratio].copy() for p in range(ratio)]
            self._decim_cache[ratio] = phases
            full = np.empty(length, dtype=np.float32)
            for p, hp in enumerate(phases):
                full[p::ratio] = hp
            # Sum over phases of buf[ratio*n + p + ratio*k] * h[p + ratio*k]
            # is the ordinary prototype FIR response centred at baseband.
            self._decim_fast[ratio] = (np.ascontiguousarray(full), length)

        taps_per_phase = max(len(p) for p in phases)
        total_taps = ratio * taps_per_phase
        tail = self._decim_tail
        if len(tail) != total_taps - 1:
            tail = np.zeros(total_taps - 1, dtype=np.complex64)
        buf = np.concatenate([tail, iq.astype(np.complex64, copy=False)])
        out_len = len(iq) // ratio
        if out_len <= 0:
            self._decim_tail = buf[-(total_taps - 1):].copy()
            return np.zeros(0, dtype=np.complex64), sr / ratio

        lib = _fast_dsp()
        fast_entry = self._decim_fast.get(ratio)
        if lib is not None and fast_entry is not None:
            out = np.empty(out_len, dtype=np.complex64)
            taps_combined, h_len = fast_entry
            if out_len >= 4096 and bool(getattr(self, "_dsp_chunk_split", True)):
                taps_ptr = _dsp_ptr(taps_combined)

                def run_chunk(offset: int, count: int) -> None:
                    in_off = offset * ratio
                    lib.sdr_fir_decimate_cf32(
                        _dsp_ptr(buf[in_off:]), len(buf) - in_off,
                        taps_ptr, h_len, ratio,
                        _dsp_ptr(out[offset:]), count,
                    )

                _run_dsp_chunks(out_len, run_chunk)
            else:
                lib.sdr_fir_decimate_cf32(
                    _dsp_ptr(buf), len(buf), _dsp_ptr(taps_combined), h_len, ratio,
                    _dsp_ptr(out), out_len,
                )
            self._decim_tail = buf[-(total_taps - 1):].copy()
            return out, sr / ratio

        if out_len >= 4096 and bool(getattr(self, "_dsp_chunk_split", True)):
            # NumPy correlate also releases the GIL: decimate output ranges
            # concurrently on every available CPU core.
            out = np.empty(out_len, dtype=np.complex64)

            def run_numpy_decim(offset: int, count: int) -> None:
                acc = None
                for p, hp in enumerate(phases):
                    hp_len = len(hp)
                    start = p + ratio * offset
                    stop = p + ratio * (offset + count + hp_len - 1)
                    phase = buf[start:stop:ratio]
                    need = count + hp_len - 1
                    if len(phase) < need:
                        phase = np.concatenate(
                            [phase, np.zeros(need - len(phase), dtype=phase.dtype)]
                        )
                    # Correlation (not convolution): phase hp[k] = h[p + ratio*k]
                    # must line up with buf[ratio*n + p + ratio*k] so the
                    # combined response is the real anti-alias prototype.
                    part = np.correlate(phase, hp, mode="valid")[:count]
                    acc = part if acc is None else acc + part
                if acc is not None:
                    out[offset:offset + count] = acc

            _run_dsp_chunks(out_len, run_numpy_decim)
            self._decim_tail = buf[-(total_taps - 1):].copy()
            return out, sr / ratio

        result = None
        for p, hp in enumerate(phases):
            phase = buf[p::ratio]
            need = out_len + len(hp) - 1
            if len(phase) < need:
                phase = np.concatenate([phase, np.zeros(need - len(phase), dtype=phase.dtype)])
            # Correlation (not convolution): phase hp[k] = h[p + ratio*k] must
            # line up with buf[ratio*n + p + ratio*k] so the combined response
            # is the real anti-alias prototype instead of a phase-swapped one.
            part = np.correlate(phase, hp, mode="valid")[:out_len]
            result = part if result is None else result + part
        self._decim_tail = buf[-(total_taps - 1):].copy()
        return result, sr / ratio

    # -- audio ----------------------------------------------------------
    async def read(self) -> AudioChunk:
        if self._reader is None:
            raise RuntimeError("device is not open")
        try:
            # One block is ~68 ms of IQ; if the stream stalls for a second the
            # rtl_tcp/USB side is dead and the engine must reconnect.
            raw = await asyncio.wait_for(self._reader.readexactly(self._block), timeout=1.0)
        except asyncio.TimeoutError as exc:
            raise ConnectionError("rtl_tcp stream timeout") from exc
        # Decimation/FIR/FFT are synchronous CPU work; run them in the
        # default worker thread so one busy receiver never blocks the
        # asyncio event loop (audio, waterfall, scanner control).
        chunk = await run_dsp_thread(lambda: self._demod(raw))
        chunk.iq_cu8 = raw
        return chunk

    def _spectrum(self, iq: np.ndarray) -> tuple[bytes, float | None, np.ndarray | None]:
        """RF panorama around the tuned frequency (fftshift'ed, N bins).

        The IQ block is split into segments, each windowed and FFT'ed, the
        power spectra are averaged (Welch).  The panorama itself is mapped in
        dB *above the tracked noise floor* (SPECTRUM_LO_DB..SPECTRUM_HI_DB):
        with ``waterfall_flatten`` the per-bin floor is tracked over time, so
        the noise band looks flat and signals stand out as peaks.  Also
        returns the noise power (dBFS) inside the demodulator channel, which
        is what the scanner compares with ``squelch_db``.
        """
        n = self.spectrum_bins
        segments = len(iq) // n
        if segments < 1:
            return b"", None, None
        # Android's native DSP path uses 4 Welch segments to keep the frame
        # budget below the live audio cadence on slow 32-bit boxes.
        max_segments = 4 if _fast_dsp() is not None else _SPECTRUM_SEGMENTS
        segments = min(segments, max_segments)
        window, coherent_gain = _spectrum_window(n)
        data = iq[: segments * n].reshape(segments, n)
        if getattr(self, "_spectrum_remove_segment_dc", False):
            # Zero-IF receivers (HackRF) leave a strong LO leakage spike; a
            # per-FFT-segment complex mean removal keeps the centre bins flat
            # even when the DC offset drifts between blocks.
            data = data - data.mean(axis=1, keepdims=True)
        spec = np.fft.fftshift(np.fft.fft(data * window, axis=1), axes=1)
        amp = np.abs(spec) / (n * coherent_gain)
        psd = (amp * amp).mean(axis=0)
        power_scale = float(getattr(self, "_spectrum_power_scale", 1.0) or 1.0)
        if power_scale != 1.0:
            psd = psd * power_scale
        if getattr(self, "_spectrum_remove_segment_dc", False) and n >= 16:
            # Fill the residual LO-leakage bins from their neighbours so the
            # waterfall has no bright/dark stripe at the zero-IF centre.
            c = n // 2
            lo = psd[c - 3:c - 1]
            hi = psd[c + 2:c + 4]
            if len(lo) and len(hi):
                psd[c - 1:c + 2] = 0.5 * (float(np.mean(lo)) + float(np.mean(hi)))

        # Robust noise-density estimate: a low percentile of the bins ignores
        # the signal itself (narrow or wideband) and measures the noise floor.
        # Convert from per-bin PSD to the power inside the demod channel.
        noise_db: float | None = None
        noise_bin_db: float | None = None
        try:
            p_low = float(np.percentile(psd, 3.0))
            noise_factor = float(np.mean(window * window)) / (coherent_gain * coherent_gain)
            bandwidth = float(self._effective_bandwidth())
            # The Welch PSD is averaged over `segments` FFTs, so each bin
            # follows a chi-square distribution with df=2*segments degrees of
            # freedom. Use the 3rd percentile so a crowded band (e.g. a 2.4 MHz
            # span full of strong FM stations) still finds the true noise
            # floor instead of lifting it with signal bins. Correct it up to
            # the mean with the Wilson-Hilferty quantile approximation.
            df = max(2.0, 2.0 * segments)
            z_low = -1.8807936081512509  # 3rd percentile of N(0,1)
            base_q = 1.0 - 2.0 / (9.0 * df) + z_low * math.sqrt(2.0 / (9.0 * df))
            q_low = df * base_q * base_q * base_q
            noise_mean_bin = p_low * (df / max(q_low, 1e-9))
            noise_bin_db = float(10.0 * np.log10(noise_mean_bin + 1e-18))
            noise_power = noise_mean_bin * (bandwidth * n / float(self.sample_rate)) / max(noise_factor, 1e-9)
            noise_db = float(10.0 * np.log10(noise_power + 1e-18))
        except Exception:  # noqa: BLE001
            noise_db = None
            noise_bin_db = None

        # Display PSD: optional temporal averaging reduces noise speckle.
        avg = max(1, int(self.waterfall_avg))
        if avg > 1:
            if self._avg_psd is None or len(self._avg_psd) != n:
                self._avg_psd = psd.astype(np.float64, copy=True)
            else:
                self._avg_psd += (psd - self._avg_psd) * (1.0 / float(avg))
            disp_psd = self._avg_psd
        else:
            self._avg_psd = None
            disp_psd = psd
        db = 10.0 * np.log10(disp_psd + 1e-18)
        # Raw PSD (before flattening/normalisation) for multi-device stitching.
        psd_db = db.astype(np.float32, copy=True)

        if self.waterfall_flatten:
            # Stateless baseline (morphological opening): removes tuner slope
            # and ripple without ever learning steady signals as noise.  The
            # displayed PSD is already temporally averaged, so centring on its
            # median keeps the noise row brightness stable (no horizontal
            # banding between waterfall rows).
            base = _flatten_baseline(db)
            rel = db - base
            rel = rel - float(np.median(rel))
        else:
            # Relative to the median noise density of the displayed frame.
            rel = db - float(np.median(db))

        scaled = (rel - SPECTRUM_LO_DB) / (SPECTRUM_HI_DB - SPECTRUM_LO_DB)
        panorama = np.clip(scaled * 255.0, 0.0, 255.0).astype(np.uint8).tobytes()
        return panorama, noise_db, psd_db

    def _demod(self, raw: bytes) -> AudioChunk:
        return self._demod_iq(parse_cu8_iq(raw))

    def _downconvert_decimate(self, iq: np.ndarray, sr: float) -> tuple[np.ndarray, float]:
        """Apply the software VFO and decimate to the demodulator rate.

        At high sample rates a full-rate complex mix plus a two-stage low-pass
        decimator is the most expensive part of the pipeline.  Folding the
        VFO offset into the first decimation stage's coefficients removes the
        full-rate mixer; only the small intermediate-rate residual phasor and
        the final low-pass stage remain.
        """
        offset = float(self._offset_hz or 0.0)
        input_scale = float(getattr(self, "_input_iq_scale", 1.0) or 1.0)
        if sr < _FAST_DECIM_MIN_SR or not offset:
            if offset:
                iq = self._mix_iq(iq, sr)
            out, work_rate = self._decimate_iq(iq)
            if input_scale != 1.0:
                out = out * np.float32(1.0 / input_scale)
            return out, work_rate

        state = {"phase": self._mix_phase}

        def mix_residual(buf: np.ndarray, first_rate: float) -> np.ndarray:
            if not len(buf) or first_rate <= 0:
                return buf
            res_hz = ((offset + first_rate / 2.0) % first_rate) - first_rate / 2.0
            if abs(res_hz) < 1e-6:
                return buf
            delta = -2.0 * math.pi * res_hz / first_rate
            phase = state["phase"]
            lib = _fast_dsp()
            native_mix = getattr(lib, "sdr_mix_residual_cf32", None) if lib else None
            if native_mix is not None:
                data = buf if (buf.dtype == np.complex64 and buf.flags.c_contiguous) else np.ascontiguousarray(buf, dtype=np.complex64)
                ph = ctypes.c_double(phase)
                native_mix(_dsp_ptr(data), int(len(data)), float(delta), ctypes.byref(ph))
                state["phase"] = float(ph.value)
                return data
            phases = phase + delta * np.arange(len(buf), dtype=np.float64)
            rot = np.empty(len(buf), dtype=np.complex64)
            rot.real = np.cos(phases)
            rot.imag = np.sin(phases)
            state["phase"] = float((phase + delta * len(buf)) % (2.0 * math.pi))
            return np.multiply(buf, rot)

        out, work_rate = self._decimate_iq(
            iq,
            first_shift_hz=offset,
            first_stage_cb=mix_residual,
        )
        self._mix_phase = state["phase"]
        if input_scale != 1.0:
            out = out * np.float32(1.0 / input_scale)
        return out, work_rate

    def _mix_iq(self, iq: np.ndarray, sr: float) -> np.ndarray:
        """Mix the software VFO to DC, caching the chunk phasor table.

        The old code evaluated exp(j*phase) for every sample on every block,
        which alone took ~10 ms at 50 MS/s.  The phasor table is built once
        for the current offset and then rotated by a scalar each block.
        """
        offset = float(self._offset_hz or 0.0)
        if not offset:
            return iq
        n = len(iq)
        if n <= 0:
            return iq
        delta = -2.0 * math.pi * offset / float(sr)
        key = (offset, float(sr), int(n))
        rot = self._mix_rot
        phase = float(self._mix_phase)
        rot_phase = float(self._mix_rot_phase)
        phase_delta = abs(((rot_phase - phase + math.pi) % (2.0 * math.pi)) - math.pi)
        rebuild = (
            rot is None
            or len(rot) != n
            or self._mix_key != key
            or phase_delta > 1e-6
            or self._mix_rot_age >= 512
        )
        if rebuild:
            # Build the phasor table from a small block and per-block
            # rotations: a direct cos/sin over 540k samples takes ~19 ms,
            # this takes ~1.3 ms and keeps the same accuracy.
            block = 4096
            nblocks = (n + block - 1) // block
            local_phase = delta * np.arange(block, dtype=np.float64)
            local = np.empty(block, dtype=np.complex64)
            local.real = np.cos(local_phase)
            local.imag = np.sin(local_phase)
            starts_phase = phase + delta * block * np.arange(nblocks, dtype=np.float64)
            starts = np.empty(nblocks, dtype=np.complex64)
            starts.real = np.cos(starts_phase)
            starts.imag = np.sin(starts_phase)
            full = np.empty(nblocks * block, dtype=np.complex64)
            np.multiply(starts[:, None], local[None, :], out=full.reshape(nblocks, block))
            rot = full[:n]
            self._mix_rot = rot
            self._mix_key = key
            self._mix_rot_phase = phase
            self._mix_rot_age = 0
        out = self._mix_out
        if out is None or len(out) != n:
            out = np.empty(n, dtype=np.complex64)
            self._mix_out = out
        np.multiply(iq, rot, out=out)
        step = delta * n
        phase = (phase + step) % (2.0 * math.pi)
        self._mix_phase = phase
        self._mix_rot_phase = phase
        age = self._mix_rot_age
        if age < 511:
            np.multiply(rot, np.complex64(complex(math.cos(step), math.sin(step))), out=rot)
        self._mix_rot_age = age + 1
        return out

    def _demod_iq(self, iq: np.ndarray, compute_spectrum: bool = True) -> AudioChunk:
        sr = float(self.sample_rate)
        if getattr(self, "_compute_mode", "full") == "skip":
            # The receiver is only feeding raw IQ to the UVD decoder or being
            # drained; skip audio/FFT work entirely.
            return AudioChunk(pcm=b"", rssi=-100.0, ts=time.time())
        spectrum = b""
        noise_db: float | None = None
        psd_db: np.ndarray | None = None
        if compute_spectrum:
            interval = max(1, int(getattr(self, "_spectrum_emit_every", 1) or 1))
            spectrum_due = True
            if interval > 1:
                idx = int(getattr(self, "_spectrum_chunk_index", 0))
                spectrum_due = (idx % interval) == 0
                self._spectrum_chunk_index = (idx + 1) % interval
            time_gate = float(getattr(self, "_spectrum_min_interval", 0.0) or 0.0)
            if spectrum_due and time_gate > 0.0:
                # USB transfers arrive in bursts; pace waterfall rows by wall time
                # instead of chunk count so the waterfall cadence stays smooth.
                now_ts = time.monotonic()
                last_ts = float(getattr(self, "_last_spectrum_emit_ts", 0.0) or 0.0)
                if last_ts > 0.0 and now_ts - last_ts < time_gate:
                    spectrum_due = False
                else:
                    self._last_spectrum_emit_ts = now_ts
            if spectrum_due:
                try:
                    spectrum, noise_db, psd_db = self._spectrum(iq)
                    self._last_noise_db = noise_db
                except Exception:  # noqa: BLE001 - the waterfall must never break audio
                    spectrum = b""
                    noise_db = None
                    psd_db = None
            else:
                noise_db = getattr(self, "_last_noise_db", None)
        if compute_spectrum and getattr(self, "_compute_mode", "full") == "spectrum":
            power = float(np.mean(np.abs(iq) ** 2)) if len(iq) else 0.0
            rssi = 10.0 * math.log10(power + 1e-12)
            return AudioChunk(
                pcm=b"",
                rssi=float(rssi),
                ts=time.time(),
                spectrum=spectrum or None,
                spectrum_bins=len(spectrum),
                spectrum_span_hz=sr,
                noise_db=noise_db,
                psd_db=psd_db,
                psd_span_hz=sr,
            )
        work_rate = sr
        try:
            # Software VFO + decimation (the fast high-rate path folds the
            # VFO offset into the first decimation stage filter).
            iq_dec, work_rate = self._downconvert_decimate(iq, sr)
        except Exception:  # noqa: BLE001 - never break audio because of the decimator
            try:
                mixed = self._mix_iq(iq, sr) if self._offset_hz else iq
                iq_dec, work_rate = self._decimate_iq(mixed)
                scale = float(getattr(self, "_input_iq_scale", 1.0) or 1.0)
                if scale != 1.0:
                    iq_dec = iq_dec * np.float32(1.0 / scale)
            except Exception:  # noqa: BLE001
                iq_dec, work_rate = iq, sr
        fresh_filter = len(self._iq_tail) == 0
        try:
            iq = self._filter_iq(iq_dec, work_rate)
        except Exception:  # noqa: BLE001 - never break audio because of the filter
            iq = iq_dec
        if fresh_filter:
            self._base_tail = np.zeros(0, dtype=np.float32)
        power = float(np.mean(np.abs(iq) ** 2)) if len(iq) else 0.0
        rssi = 10.0 * np.log10(power + 1e-12)

        if self._mode in DIGITAL_MODES:
            # Digital modes need the FM discriminator waveform, not voice.
            try:
                disc = self._discriminator_pcm(iq, work_rate)
            except Exception:  # noqa: BLE001 - never break audio on DSP errors
                log.exception("discriminator failed")
                disc = b""
            return AudioChunk(
                pcm=b"",
                rssi=float(rssi),
                ts=time.time(),
                spectrum=spectrum or None,
                spectrum_bins=len(spectrum),
                spectrum_span_hz=sr,
                noise_db=noise_db,
                psd_db=psd_db,
                psd_span_hz=sr,
                digital_pcm=disc,
                digital_mode=self._mode,
            )

        if self._mode == "wfm":
            # Wideband FM: instantaneous frequency, scaled to +-1 for 75 kHz.
            d = iq[1:] * np.conj(iq[:-1])
            base = np.angle(d).astype(np.float32) * (
                work_rate / (2.0 * np.pi * WFM_DEVIATION)
            )
        elif self._mode == "am":
            base = np.abs(iq)
            base = base - float(np.mean(base)) if len(base) else base
        else:
            d = iq[1:] * np.conj(iq[:-1])
            base = np.angle(d).astype(np.float32) / (np.pi / 2.0)

        decim = max(1, int(round(work_rate / OUT_SR)))
        lib = _fast_dsp()
        if (
            lib is not None
            and self.filter_audio
            and len(base) > 0
            and len(base) + len(self._base_tail) >= decim
        ):
            audio = self._audio_filter_decimate_fast(base, work_rate, decim, lib)
            n = len(audio)
            if n <= 0:
                return AudioChunk(pcm=b"", rssi=float(rssi), ts=time.time(), spectrum=spectrum or None,
                                  spectrum_bins=len(spectrum), spectrum_span_hz=sr, noise_db=noise_db,
                                  psd_db=psd_db, psd_span_hz=sr)
        else:
            base = self._filter_audio_lowpass(base, work_rate)
            tail = self._base_tail
            if len(tail):
                base = np.concatenate((tail, base))
            n = len(base) // decim
            self._base_tail = base[n * decim:].copy()
            if n <= 0:
                return AudioChunk(pcm=b"", rssi=float(rssi), ts=time.time(), spectrum=spectrum or None,
                                  spectrum_bins=len(spectrum), spectrum_span_hz=sr, noise_db=noise_db,
                                  psd_db=psd_db, psd_span_hz=sr)
            # The low-pass above already suppresses aliases; decimate by picking
            # the centre of each group instead of averaging (no box-car droop).
            audio = base[: n * decim:decim].astype(np.float32, copy=False)
        audio = audio - float(np.mean(audio))          # DC block

        if self._mode == "wfm":
            # Broadcast FM pre-emphasis is 50 us; undo it with a one-pole
            # low-pass.  The state is kept between blocks for continuity.
            alpha = 1.0 - float(np.exp(-1.0 / (OUT_SR * DEEMPH_TAU)))
            lib_w = _fast_dsp()
            if lib_w is not None and len(audio) > 0:
                if not audio.flags.c_contiguous:
                    audio = np.ascontiguousarray(audio)
                state = ctypes.c_float(self._deemph)
                lib_w.sdr_deemph_f32(
                    _dsp_ptr(audio), len(audio), ctypes.c_float(alpha),
                    ctypes.cast(ctypes.pointer(state), ctypes.c_void_p),
                )
                self._deemph = float(state.value)
            else:
                filtered = np.empty_like(audio)
                state = self._deemph
                for i in range(len(audio)):
                    state += alpha * (float(audio[i]) - state)
                    filtered[i] = state
                self._deemph = state
                audio = np.clip(filtered * 0.9, -1.0, 1.0)
        else:
            audio = np.clip(audio * 1.5, -1.0, 1.0)    # soft limiter

        pcm = (audio * 32767.0).astype(np.int16).tobytes()
        return AudioChunk(
            pcm=pcm,
            rssi=float(rssi),
            ts=time.time(),
            spectrum=spectrum or None,
            spectrum_bins=len(spectrum),
            spectrum_span_hz=sr,
            noise_db=noise_db,
            psd_db=psd_db,
            psd_span_hz=sr,
        )

    # Discriminator output scaling: roughly +-3000 for DMR outer symbols and
    # +-8100 for P25 (DSD-FME's adaptive slicer handles either, but this keeps
    # the quantisation noise low without clipping).
    _DISC_GAIN = 1.5

    def _discriminator_pcm(self, iq: np.ndarray, work_rate: float) -> bytes:
        """FM discriminator audio at 48 kHz PCM16LE (16 kHz base upsampled x3)."""
        n = len(iq)
        if n < 2:
            return b""
        d = iq[1:] * np.conj(iq[:-1])
        inst = np.angle(d).astype(np.float32)           # radians at work_rate
        n16 = max(1, int(round(n * 16000.0 / work_rate)))  # keep block duration
        src_n = len(inst)
        if src_n < 1:
            return bytes(n16 * 6)
        if src_n != n16:
            positions = np.arange(n16, dtype=np.float64) * (src_n / float(n16))
            positions = np.minimum(positions, src_n - 1.0)
            inst16 = np.interp(positions, np.arange(src_n, dtype=np.float64), inst)
        else:
            inst16 = inst
        # Hz -> int16 units: f = inst * work_rate / (2*pi)
        freqs = (inst16.astype(np.float64) * (work_rate / (2.0 * math.pi)) * self._DISC_GAIN)
        n48 = n16 * 3
        # 16 kHz -> 48 kHz with linear interpolation (voice/discriminator < 8 kHz).
        x48 = np.interp(np.arange(n48, dtype=np.float64) / 3.0,
                        np.arange(n16, dtype=np.float64), freqs)
        return np.clip(x48, -32767.0, 32767.0).astype("<i2").tobytes()
