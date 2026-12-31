# SPDX-License-Identifier: GPL-3.0-or-later
"""Configurable SDR emulator for development and client testing.

WAV files from a folder are played as simultaneous virtual stations inside the
currently visible span (sample rate up to 50 MS/s).  When a station's file
ends it takes the next WAV and a new frequency; other stations keep playing.
The spectrum and demodulated audio are generated analytically.  For the
wideband scanner the emulator also synthesizes real IQ together with the
matching panorama at the full selected span (up to 50 MHz), so
scanning/recording/filter tests cover the whole visible band.
"""
from __future__ import annotations

import asyncio
import logging
import math
import random
import time
import wave
from pathlib import Path

import numpy as np

from .. import config
from ..models import SdrInfo
from .base import (
    SPECTRUM_BINS,
    SPECTRUM_HI_DB,
    SPECTRUM_LO_DB,
    AudioChunk,
    SdrDevice,
    run_dsp_thread,
)

log = logging.getLogger(__name__)

AUDIO_SR = 16000.0
CHUNK_SAMPLES = 1600  # 100 ms of audio
MIN_RATE = 240_000
MAX_RATE = 50_000_000
DEFAULT_RATE = 240_000
_MODES = ("am", "nfm", "wfm", "usb", "lsb")
_CHANNEL_BW = {
    "am": 9000.0,
    "nfm": 12500.0,
    "wfm": 200000.0,
    "usb": 3000.0,
    "lsb": 3000.0,
}
_FILTER_BAND = {
    "am": (100.0, 5200.0),
    "nfm": (300.0, 3400.0),
    "wfm": (30.0, 7900.0),
    "usb": (300.0, 2800.0),
    "lsb": (300.0, 2800.0),
}
_WAV_CACHE: dict[str, tuple[float, np.ndarray]] = {}
# Complex exponential lookup table used by the wideband IQ generator.  Indexing
# a table is much faster than calling exp() for every sample at 50 MS/s.
_IQ_LUT_N = 1 << 13
_IQ_LUT_MASK = _IQ_LUT_N - 1
_IQ_LUT = np.exp(2j * np.pi * np.arange(_IQ_LUT_N) / _IQ_LUT_N).astype(np.complex64)
# Overall IQ noise/signal level.  The RF SNR stays exactly snr_db, while the
# demodulated audio sits at a normal listening level (the scanner's voice/noise
# gate expects audible PCM, not -60 dBFS signals).
_IQ_GAIN = 100.0
_IQ_K64_CACHE: dict[int, np.ndarray] = {}
_IQ_STEP_CACHE: dict[tuple[int, int], tuple[np.ndarray, np.ndarray]] = {}


def _audio_rms(audio: np.ndarray) -> float:
    if audio.size == 0:
        return 0.0
    return float(np.sqrt(np.mean(np.square(audio, dtype=np.float64))))


def _load_wav(path: Path) -> np.ndarray | None:
    try:
        st = path.stat()
        cached = _WAV_CACHE.get(str(path))
        if cached and cached[0] == st.st_mtime and cached[1].size > 0:
            return cached[1]
        with wave.open(str(path), "rb") as wf:
            ch = max(1, int(wf.getnchannels()))
            width = int(wf.getsampwidth())
            sr = max(1, int(wf.getframerate()))
            frames = int(wf.getnframes())
            if frames <= 0:
                return None
            max_frames = int(sr * 120)
            raw = wf.readframes(min(frames, max_frames))
        if width == 1:
            data = (np.frombuffer(raw, dtype=np.uint8).astype(np.float32) - 128.0) / 128.0
        elif width == 2:
            data = np.frombuffer(raw, dtype="<i2").astype(np.float32) / 32768.0
        elif width == 3:
            b = np.frombuffer(raw, dtype=np.uint8)
            n = (b.size // 3) * 3
            b = b[:n].reshape(-1, 3).astype(np.int32)
            v = b[:, 0] | (b[:, 1] << 8) | (b[:, 2] << 16)
            v = np.where(v & 0x800000, v - 0x1000000, v)
            data = v.astype(np.float32) / 8388608.0
        elif width == 4:
            data = np.frombuffer(raw, dtype="<i4").astype(np.float32) / 2147483648.0
        else:
            return None
        if ch > 1:
            n = (data.size // ch) * ch
            data = data[:n].reshape(-1, ch).mean(axis=1)
        data = np.asarray(data, dtype=np.float32)
        if data.size < 16:
            return None
        if sr != int(AUDIO_SR):
            out_len = max(16, int(round(data.size * AUDIO_SR / sr)))
            x_old = np.linspace(0.0, 1.0, data.size, endpoint=False)
            x_new = np.linspace(0.0, 1.0, out_len, endpoint=False)
            data = np.interp(x_new, x_old, data).astype(np.float32)
        data -= float(data.mean())
        peak = float(np.max(np.abs(data))) if data.size else 0.0
        if peak > 1e-6:
            data *= np.float32(0.9 / peak)
        _WAV_CACHE[str(path)] = (st.st_mtime, data)
        return data
    except Exception as exc:  # noqa: BLE001
        log.debug("mock: cannot load %s: %s", path, exc)
        return None


def _folder_wavs(folder: str, subdirs: bool) -> list[Path]:
    text = str(folder or "").strip()
    if not text:
        return []
    root = Path(text).expanduser()
    if not root.is_dir():
        return []
    try:
        files = list(root.rglob("*") if subdirs else root.iterdir())
    except OSError:
        return []
    out = [p for p in files if p.is_file() and p.suffix.lower() == ".wav"]
    out.sort(key=lambda p: str(p).lower())
    return out


def _synthetic_tone(freq: float, seconds: float = 3.0) -> np.ndarray:
    n = int(AUDIO_SR * seconds)
    t = np.arange(n, dtype=np.float32) / np.float32(AUDIO_SR)
    return (0.55 * np.sin(2.0 * np.pi * freq * t)).astype(np.float32)


def _filter_stream(audio: np.ndarray, st: dict, mode: str) -> np.ndarray:
    """Stateful one-pole low/high-pass filter (no per-chunk FFT clicks)."""
    lo, hi = _FILTER_BAND.get(mode, _FILTER_BAND["nfm"])
    lp_alpha = 1.0 - math.exp(-2.0 * math.pi * hi / AUDIO_SR)
    hp_alpha = 1.0 - math.exp(-2.0 * math.pi * lo / AUDIO_SR)
    lp_a = float(st.get("lp_a", 0.0))
    lp_b = float(st.get("lp_b", 0.0))
    hp_a = float(st.get("hp_a", 0.0))
    hp_b = float(st.get("hp_b", 0.0))
    out = np.empty(audio.size, dtype=np.float32)
    for i, sample in enumerate(audio.tolist()):
        lp_a += lp_alpha * (sample - lp_a)
        lp_b += lp_alpha * (lp_a - lp_b)
        hp_a += hp_alpha * (lp_b - hp_a)
        hp_b += hp_alpha * (hp_a - hp_b)
        out[i] = lp_b - hp_b
    st["lp_a"], st["lp_b"], st["hp_a"], st["hp_b"] = lp_a, lp_b, hp_a, hp_b
    return out


class MockDevice(SdrDevice):
    """Configurable SDR emulator fed from WAV files."""

    def __init__(self, dev_id: str = "mock0") -> None:
        self.info = SdrInfo(
            id=dev_id,
            name="Mock SDR (емулятор)",
            driver="mock",
            min_freq=24_000_000,
            max_freq=1_700_000_000,
            sample_rate=DEFAULT_RATE,
            tuner="mock",
            max_sample_rate=MAX_RATE,
            gain_db=None,
        )
        self._freq = 145_500_000
        self._mode = "nfm"
        self._offset_hz = 0.0
        self._window_center = self._freq
        self._settings: dict = {}
        self._files: list[Path] = []
        self._stations: list[dict] = []
        self._active = 0
        self._layout_counter = 0
        self._file_cursor = 0
        self._rng = np.random.default_rng()
        self._noise_state: np.ndarray | None = None
        self._next_emit = 0.0
        self._next_iq_emit = 0.0
        self._compute_mode = "full"
        self._wideband_iq = False
        self.spectrum_bins = SPECTRUM_BINS
        self.spectrum_span = float(DEFAULT_RATE)
        self.bandwidth_hz: int | None = None
        self.waterfall_avg = 2
        self.waterfall_flatten = False
        self._opened = False
        self.apply_mock_settings()

    # -- configuration / stations ---------------------------------------
    def apply_mock_settings(self, settings: dict | None = None) -> dict:
        """Reload WAV folder, rebuild virtual stations and apply live."""
        new_settings = dict(settings) if settings is not None else config.mock_settings()
        self._settings = new_settings
        self._files = _folder_wavs(new_settings.get("folder", ""), bool(new_settings.get("subdirs", True)))
        self._layout_stations(force=True)
        log.info(
            "mock emulator: folder=%s files=%d stations=%d mode=%s snr=%.1f hop=%s",
            new_settings.get("folder", "") or "—",
            len(self._files),
            len(self._stations),
            new_settings.get("modulation", "random"),
            float(new_settings.get("snr_db", 22.0)),
            bool(new_settings.get("hop", True)),
        )
        return self.mock_status()

    def reshuffle(self) -> dict:
        self._layout_counter += 1
        self._layout_stations(force=True)
        return self.mock_status()

    def _audio_for(self, path: Path | None, index: int) -> np.ndarray:
        if path is not None:
            data = _load_wav(path)
            if data is not None and data.size > 0:
                return data
        return _synthetic_tone(420.0 + 170.0 * (index % 5))

    def _layout_stations(self, force: bool = False) -> None:
        cfg = self._settings or config.mock_settings()
        count = max(1, min(12, int(cfg.get("stations", 4))))
        seed = int(cfg.get("seed", 0))
        if force and seed > 0:
            self._layout_counter += 1
        rng = random.Random(seed + self._layout_counter * 7919) if seed > 0 else random.Random()
        mode_setting = str(cfg.get("modulation", "random")).lower()
        snr = max(5.0, min(50.0, float(cfg.get("snr_db", 22.0))))
        span = float(self.info.sample_rate)
        center = int(self._window_center or self._freq)
        if count == 1:
            slots = [0.0]
        else:
            width = 0.80 / count
            slots = [-0.40 + width * (i + 0.5) for i in range(count)]
            slots = [s + rng.uniform(-width * 0.35, width * 0.35) for s in slots]
        rng.shuffle(slots)
        files = list(self._files)
        if files:
            rng.shuffle(files)
        else:
            files = [None] * count  # type: ignore[list-item]
        stations: list[dict] = []
        for i in range(count):
            mode = mode_setting if mode_setting in _MODES else rng.choice(_MODES)
            path = files[i % len(files)] if files else None
            freq = int(round(center + slots[i] * span))
            audio = self._audio_for(path, i)
            stations.append({
                "path": str(path) if path is not None else "",
                "name": path.name if path is not None else f"Тестовий тон {420 + 170 * (i % 5)} Гц",
                "freq": freq,
                "mode": mode,
                "snr_db": snr,
                "audio": audio,
                "rms": _audio_rms(audio),
                "pos": 0.0 if seed > 0 else rng.uniform(0.0, 1.0),
                "iq_pos": 0.0,
                "iq_phase": 0.0,
                "iq_carrier": rng.uniform(0.0, 2.0 * math.pi),
                "lp_a": 0.0, "lp_b": 0.0, "hp_a": 0.0, "hp_b": 0.0,
            })
        for st in stations:
            st["pos"] = int(float(st["pos"]) * max(1, st["audio"].size))
        self._stations = stations
        self._active = 0
        self._file_cursor = len(stations)
        self._window_center = center

    def mock_status(self) -> dict:
        return {
            "active": True,
            "folder": self._settings.get("folder", ""),
            "files": len(self._files),
            "file_names": [p.name for p in self._files[:200]],
            "hop": False,
            "stations": [
                {
                    "name": st["name"],
                    "path": st["path"],
                    "freq_hz": int(st["freq"]),
                    "offset_hz": int(st["freq"] - self._freq),
                    "mode": st["mode"],
                    "snr_db": st["snr_db"],
                    "active": True,
                }
                for st in self._stations
            ],
            "window_center_hz": int(self._window_center),
            "span_hz": int(self.info.sample_rate),
        }

    # -- receiver interface ---------------------------------------------
    def normalize_sample_rate(self, hz: int) -> int:
        try:
            value = int(round(float(hz)))
        except (TypeError, ValueError):
            value = self.info.sample_rate or DEFAULT_RATE
        return max(MIN_RATE, min(MAX_RATE, value))

    def set_offset(self, hz: float) -> bool:
        try:
            self._offset_hz = float(hz)
        except (TypeError, ValueError):
            return False
        return True

    async def skip(self) -> None:
        await asyncio.sleep(0.01)

    async def drain(self, quiet: float = 0.02, budget: float = 0.08) -> int:
        return 0

    def set_spectrum_bins(self, bins: int) -> None:
        bins = int(bins)
        if 128 <= bins <= 4096 and (bins & (bins - 1)) == 0:
            self.spectrum_bins = bins

    def set_bandwidth(self, hz: int | None) -> None:
        if hz is None:
            self.bandwidth_hz = None
            return
        hz = int(hz)
        if 500 <= hz <= 250_000:
            self.bandwidth_hz = hz

    def set_waterfall_config(self, avg: int | None = None, flatten: bool | None = None) -> None:
        if avg is not None:
            self.waterfall_avg = max(1, min(12, int(avg)))
        if flatten is not None:
            self.waterfall_flatten = bool(flatten)

    async def set_gain(self, db: float | None) -> bool:
        if db is None:
            self.info.gain_db = None
            return True
        try:
            value = float(db)
        except (TypeError, ValueError):
            return False
        if not math.isfinite(value):
            return False
        self.info.gain_db = round(max(0.0, min(50.0, value)), 1)
        return True

    async def set_sample_rate(self, hz: int) -> bool:
        try:
            hz = int(hz)
        except (TypeError, ValueError):
            return False
        if not (MIN_RATE <= hz <= MAX_RATE):
            return False
        self.info.sample_rate = hz
        self.spectrum_span = float(hz)
        self._window_center = self._freq
        self._layout_stations(force=False)
        return True

    async def open(self) -> None:
        if not self._opened:
            self._opened = True
            self.apply_mock_settings(self._settings or None)

    async def close(self) -> None:
        self._opened = False

    async def tune(self, freq: int, mode: str) -> None:
        freq = int(freq)
        self._mode = str(mode or self._mode)
        self._freq = freq
        self._offset_hz = 0.0
        span = float(self.info.sample_rate)
        if abs(freq - int(self._window_center)) > span * 0.48 or not self._stations:
            self._window_center = freq
            self._layout_stations(force=False)

    def _is_visible_mode(self, st: dict, span: float) -> bool:
        return abs(float(st["freq"] - self._freq)) <= span * 0.49

    def _station_tolerance(self, mode: str) -> float:
        return max(15_000.0, _CHANNEL_BW.get(mode, 12_500.0) * 0.55)

    def _near_tuned(self, st: dict) -> bool:
        # Effective VFO = LO centre + click/offset tune.  Clicking a peak on
        # the waterfall only changes offset, so this must be included here or
        # the audio stays silent until the signal is moved to the centre.
        vfo = float(self._freq) + float(self._offset_hz)
        return abs(float(st["freq"]) - vfo) <= self._station_tolerance(st["mode"])

    def _retune_station(self, stations: list[dict], index: int, rng: np.random.Generator) -> None:
        """When a station's WAV finishes: take the next file and a new frequency."""
        st = stations[index]
        span = float(self.info.sample_rate)
        center = int(self._window_center or self._freq)
        occupied = [float(other["freq"]) for j, other in enumerate(stations) if j != index]
        min_sep = max(span * 0.05, 30_000.0)
        old_freq = float(st["freq"])
        chosen: int | None = None
        for _ in range(30):
            cand = int(round(center + rng.uniform(-0.42, 0.42) * span))
            if abs(cand - old_freq) < min_sep * 0.5:
                continue
            if all(abs(cand - other) >= min_sep for other in occupied):
                chosen = cand
                break
        if chosen is None:
            chosen = int(round(center + rng.uniform(-0.42, 0.42) * span))
        st["freq"] = chosen
        if self._files:
            path = self._files[self._file_cursor % len(self._files)]
            self._file_cursor += 1
            audio = _load_wav(path)
            if audio is not None and audio.size > 0:
                st["path"] = str(path)
                st["name"] = path.name
                st["audio"] = audio
                st["rms"] = _audio_rms(audio)
        st["pos"] = 0
        st["iq_pos"] = 0.0
        st["iq_phase"] = 0.0
        st["iq_carrier"] = float(rng.uniform(0.0, 2.0 * math.pi))
        st["_carrier_key"] = None
        st["lp_a"] = st["lp_b"] = st["hp_a"] = st["hp_b"] = 0.0

    def set_wideband_iq_enabled(self, enabled: bool) -> None:
        self._wideband_iq = bool(enabled)

    def set_compute_mode(self, mode: str) -> None:
        value = str(mode or "full").strip().lower()
        self._compute_mode = value if value in ("full", "spectrum", "skip") else "full"

    def _render_raw_iq(self) -> tuple[np.ndarray, float, bytes]:
        """Wideband scanner block: IQ + panorama for every station at once.

        The read loop uses ``raw_iq`` for channel demodulation and the analytic
        panorama for waterfall/peak selection, so both must describe the same
        tuned span.  Synthesis is lookup-table based and keeps per-channel SNR
        equal to ``snr_db`` in the station's own bandwidth.
        """
        rate = float(self.info.sample_rate)
        # Pick the block length so it covers a whole number of 16 kHz audio
        # samples.  Most rates (240 k / 3.2 M / 8 M / 50 M ...) are an exact
        # integer multiple of 16 kHz: then the baseband can be upsampled with
        # np.repeat() instead of per-sample interpolation.
        ratio = rate / AUDIO_SR
        ratio_i = int(round(ratio))
        integer_ratio = ratio_i >= 1 and abs(ratio - ratio_i) < 1e-6
        if integer_ratio:
            audio_per_block = 256
            n = audio_per_block * ratio_i
            if n > 262144:
                audio_per_block = max(1, 262144 // ratio_i)
                n = audio_per_block * ratio_i
            n = max(n, 2048)
            duration_audio = float(audio_per_block)
            m = audio_per_block + 2
        else:
            n = max(2048, min(262144, int(round(rate * 0.016))))
            step = AUDIO_SR / rate
            duration_audio = n * step
            m = int(math.ceil(duration_audio)) + 2
        sigma = 0.01 * _IQ_GAIN
        rng = self._rng
        k64 = _IQ_K64_CACHE.get(n)
        if k64 is None:
            k64 = np.arange(n, dtype=np.float64)
            _IQ_K64_CACHE[n] = k64
        cache_key = (n, int(round(rate)))
        tables = _IQ_STEP_CACHE.get(cache_key)
        if tables is None:
            step = AUDIO_SR / rate
            upos = np.arange(n, dtype=np.float64) * step
            fi = upos.astype(np.int32)
            frac = (upos - fi).astype(np.float32)
            tables = (fi, frac)
            _IQ_STEP_CACHE[cache_key] = tables
        fi, frac = tables
        # Uniform complex noise: each component variance = sigma^2 / 2.
        n_scale = np.float32(sigma * math.sqrt(1.5))
        iq = np.empty(n, dtype=np.complex64)
        iq.real = (rng.random(n, dtype=np.float32) * np.float32(2.0) - np.float32(1.0)) * n_scale
        iq.imag = (rng.random(n, dtype=np.float32) * np.float32(2.0) - np.float32(1.0)) * n_scale
        freq = float(self._freq)
        lut = _IQ_LUT
        mask = _IQ_LUT_MASK
        stations = self._stations
        ended: list[int] = []
        for idx, st in enumerate(stations):
            offset = float(st["freq"]) - freq
            if abs(offset) > rate * 0.49:
                continue
            audio = st["audio"]
            length = int(audio.size)
            if length <= 0:
                continue
            pos0 = float(st.get("iq_pos", 0.0))
            start_idx = int(pos0)
            # Low-rate audio chunk at AUDIO_SR; zero after the recording ends.
            a_lr = np.zeros(m, dtype=np.float32)
            take = min(m, max(0, length - start_idx))
            if take > 0:
                a_lr[:take] = audio[start_idx:start_idx + take]
            mode = str(st["mode"])
            rms = max(1e-4, float(st.get("rms", 0.2) or 0.2))
            bw = _CHANNEL_BW.get(mode, 12_500.0)
            noise_pow = sigma * sigma * (bw / rate)
            sig_pow = noise_pow * (10.0 ** (float(st["snr_db"]) / 10.0))
            if mode in ("nfm", "wfm"):
                dev = 3500.0 if mode == "nfm" else 75000.0
                dphi = np.float32(2.0 * math.pi * dev / AUDIO_SR) * a_lr
                # phase_lr[k] = phase at audio sample k.
                phase_lr = np.empty(m, dtype=np.float64)
                phase_lr[0] = float(st.get("iq_phase", 0.0))
                phase_lr[1:] = phase_lr[0] + np.cumsum(dphi[:-1], dtype=np.float64)
                pidx = (phase_lr * (_IQ_LUT_N / (2.0 * math.pi))).astype(np.int64) & mask
                amp = math.sqrt(sig_pow)
                c_lr = lut[pidx] * np.float32(amp)
                re_lr = c_lr.real
                im_lr = c_lr.imag
                r0 = re_lr[fi]
                bre = r0 + (re_lr[fi + 1] - r0) * frac
                i0 = im_lr[fi]
                bim = i0 + (im_lr[fi + 1] - i0) * frac
                base = bre + 1j * bim
                di = int(duration_audio)
                df = duration_audio - di
                next_phase = phase_lr[di] + (phase_lr[di + 1] - phase_lr[di]) * df
                st["iq_phase"] = float(next_phase % (2.0 * math.pi))
            elif mode == "am":
                amp = math.sqrt(sig_pow / max(1e-6, 0.1225 + 0.5625 * rms * rms))
                if integer_ratio:
                    bl = a_lr[:audio_per_block]
                    base = np.repeat(
                        (np.float32(0.35) + np.float32(0.75) * bl) * np.float32(amp),
                        ratio_i,
                    )
                else:
                    a0 = a_lr[fi]
                    a = a0 + (a_lr[fi + 1] - a0) * frac
                    base = (np.float32(0.35) + np.float32(0.75) * a) * np.float32(amp)
            else:
                # DSB approximation for sideband modes: enough for scanner
                # detection/recording.
                amp = math.sqrt(sig_pow / max(1e-6, 0.49 * rms * rms))
                if integer_ratio:
                    bl = a_lr[:audio_per_block]
                    base = np.repeat(bl * np.float32(0.7 * amp), ratio_i)
                else:
                    a0 = a_lr[fi]
                    a = a0 + (a_lr[fi + 1] - a0) * frac
                    base = a * np.float32(0.7 * amp)
            omega_turns = offset / rate
            cph_turns = float(st.get("iq_carrier", 0.0)) / (2.0 * math.pi)
            # Cache the block carrier and rotate it in place by a constant
            # complex step for each following block: one vector add/multiply
            # per station instead of rebuilding the exponential every block.
            car_key = (int(st["freq"]), cache_key)
            if st.get("_carrier_key") != car_key or "_carrier_cur" not in st:
                cidx = ((omega_turns * k64) * _IQ_LUT_N).astype(np.int64) & mask
                phase = lut[int((cph_turns % 1.0) * _IQ_LUT_N) & mask]
                st["_carrier_cur"] = (lut[cidx] * phase).astype(np.complex64)
                st["_carrier_step"] = lut[
                    int(((omega_turns * n) % 1.0) * _IQ_LUT_N) & mask
                ]
                st["_carrier_key"] = car_key
            car = st["_carrier_cur"]
            iq += base * car
            car *= st["_carrier_step"]
            st["iq_carrier"] = ((cph_turns + omega_turns * n) % 1.0) * (2.0 * math.pi)
            new_pos = pos0 + duration_audio
            st["iq_pos"] = new_pos
            if new_pos >= length - 1e-9:
                ended.append(idx)
        spectrum = self._render_spectrum(stations, rng, span=rate)
        for idx in ended:
            if idx < len(stations):
                self._retune_station(stations, idx, rng)
        return iq, sigma, spectrum

    def _render_audio(self, stations: list[dict], rng: np.random.Generator) -> tuple[np.ndarray, bool]:
        n = CHUNK_SAMPLES
        mixed = np.zeros(n, dtype=np.float32)
        audible = False
        recv_mode = str(self._mode or "nfm").lower()
        for st in stations:
            audio = st["audio"]
            length = int(audio.size)
            pos = int(st["pos"]) % max(1, length)
            take = min(n, length - pos)
            seg = audio[pos:pos + take].astype(np.float32, copy=True)
            # Short fades suppress clicks at WAV start/end and hop boundaries.
            fade = 80
            if pos == 0 and take > 0:
                f = min(fade, take)
                seg[:f] *= np.linspace(0.0, 1.0, f, dtype=np.float32)
            if pos + take >= length and take > 0:
                f = min(fade, take)
                seg[-f:] *= np.linspace(1.0, 0.0, f, dtype=np.float32)
            st["pos"] = pos + take
            if take < n:
                seg = np.pad(seg, (0, n - take))
            if st["pos"] >= length:
                st["pos"] = 0
                st["_ended"] = True
            if not self._near_tuned(st):
                # Every station keeps playing in real time, but only the one
                # selected by the VFO is mixed into the audio output.
                continue
            audible = True
            mode = str(st["mode"])
            seg = _filter_stream(seg, st, mode)
            if mode != recv_mode:
                # Wrong demodulator selected in the client: weak, distorted.
                seg *= np.float32(0.22)
            # WAV recordings already contain their own background noise —
            # do not add synthetic noise on top of the recorded audio.
            mixed += seg
        # A station whose file ended moves to a new frequency (and next WAV),
        # while all other stations keep playing untouched.
        for idx, st in enumerate(stations):
            if st.get("_ended"):
                st["_ended"] = False
                self._retune_station(stations, idx, rng)
        mixed = np.clip(mixed, -1.0, 1.0)
        return mixed, audible

    def _render_noise(self, bins: int, rng: np.random.Generator) -> np.ndarray:
        """Natural band-wide noise floor: smooth ripple + fast grain.

        The floor persists between frames (slow evolution), so the waterfall
        shows continuous band noise instead of a flat line or abrupt jumps.
        """
        if self._noise_state is None or self._noise_state.size != bins:
            self._noise_state = np.zeros(bins, dtype=np.float32)
        anchors_n = max(8, bins // 16)
        anchors = rng.normal(0.0, 1.0, anchors_n + 1).astype(np.float32)
        xs = np.arange(anchors_n + 1, dtype=np.float32)
        xi = np.linspace(0.0, anchors_n, bins, dtype=np.float32)
        ripple = np.interp(xi, xs, anchors).astype(np.float32) * np.float32(2.4)
        grain = rng.normal(0.0, 1.5, bins).astype(np.float32)
        fresh = ripple + grain
        self._noise_state = (self._noise_state * 0.80 + fresh * 0.20).astype(np.float32)
        return self._noise_state

    def _render_spectrum(
        self,
        stations: list[dict],
        rng: np.random.Generator,
        span: float | None = None,
    ) -> bytes:
        bins = max(128, int(self.spectrum_bins))
        span = float(span) if span and span > 0 else float(self.info.sample_rate)
        # Values are dB above the mean noise floor in the app's display range.
        db = self._render_noise(bins, rng).copy()
        for st in stations:
            offset = float(st["freq"] - self._freq)
            if abs(offset) > span * 0.49:
                continue
            pos = bins / 2.0 + offset / span * bins
            if pos < -2 or pos > bins + 2:
                continue
            bw = _CHANNEL_BW.get(str(st["mode"]), 12_500.0)
            # Half-width at half maximum: FWHM equals the modulated channel
            # bandwidth (WFM ~200 kHz, NFM ~12.5 kHz), with steep skirts so the
            # waterfall does not smear the signal over half a megahertz.
            hw = max(1.0, (bw / span) * bins * 0.5)
            center = int(round(pos))
            local_floor = float(db[min(bins - 1, max(0, center))])
            # The carrier sits snr_db above the local noise floor, not above a
            # hard-coded absolute level.
            peak = min(float(SPECTRUM_HI_DB), max(1.0, local_floor + float(st["snr_db"])))
            radius = max(3, int(math.ceil(hw * 2.0)))
            lo = max(0, center - radius)
            hi = min(bins, center + radius + 1)
            idx = np.arange(lo, hi, dtype=np.float32)
            u = np.abs(idx - pos) / max(1.0, hw)
            profile = peak * np.exp(-math.log(2.0) * (u ** 4))
            db[lo:hi] = np.maximum(db[lo:hi], profile)
        scaled = (db - SPECTRUM_LO_DB) / (SPECTRUM_HI_DB - SPECTRUM_LO_DB)
        return np.clip(scaled * 255.0, 0.0, 255.0).astype(np.uint8).tobytes()

    async def read(self) -> AudioChunk:
        started = time.monotonic()
        if not self._stations:
            self._layout_stations(force=True)
        if self._wideband_iq:
            iq, sigma, spectrum = await run_dsp_thread(self._render_raw_iq)
            rate = float(self.info.sample_rate)
            period = iq.size / max(1.0, rate)
            now = time.monotonic()
            if self._next_iq_emit <= 0.0 or now - self._next_iq_emit > 0.3:
                self._next_iq_emit = now + period
            delay = self._next_iq_emit - now
            if delay > 0.0:
                await asyncio.sleep(delay)
                self._next_iq_emit += period
            else:
                self._next_iq_emit = now + period
            snr = float(self._settings.get("snr_db", 22.0))
            # Noise floor of a channel with the tuned (tile) bandwidth, in the
            # same dBFS scale as the demodulator's RSSI.  The scanner adds
            # 10*log10(chan_bw/ref_bw), so each virtual channel sees its true
            # floor and the station lands snr_db above it.
            ref_bw = _CHANNEL_BW.get(str(self._mode or "nfm").lower(), 12_500.0)
            noise_db = 10.0 * math.log10(max(1e-12, sigma * sigma * ref_bw / rate))
            return AudioChunk(
                pcm=b"",
                rssi=float(noise_db + min(50.0, snr)),
                ts=time.time(),
                raw_iq=iq,
                raw_iq_scale=1.0,
                spectrum=spectrum,
                spectrum_bins=len(spectrum),
                spectrum_span_hz=rate,
                noise_db=float(noise_db),
            )
        rng = self._rng
        all_stations = list(self._stations)
        pcm_float, audible = self._render_audio(all_stations, rng)
        spectrum = self._render_spectrum(all_stations, rng)
        pcm = np.clip(pcm_float * 32767.0, -32768.0, 32767.0).astype("<i2").tobytes()
        snr = float(self._settings.get("snr_db", 22.0))
        rssi = (-80.0 + min(50.0, snr)) if audible else -82.0
        # Real-time pacing: one 100 ms chunk per 100 ms deadline, independent
        # of CPU time spent above (no faster-than-realtime drift / underruns).
        period = CHUNK_SAMPLES / AUDIO_SR
        now = time.monotonic()
        if self._next_emit <= 0.0 or now - self._next_emit > 0.3:
            self._next_emit = now + period
        delay = self._next_emit - now
        if delay > 0.0:
            await asyncio.sleep(delay)
            self._next_emit += period
        else:
            self._next_emit = now + period
        return AudioChunk(
            pcm=pcm,
            rssi=rssi,
            ts=time.time(),
            spectrum=spectrum,
            spectrum_bins=len(spectrum),
            spectrum_span_hz=float(self.info.sample_rate),
            noise_db=-80.0,
        )

    def hardware_options(self) -> dict:
        return {
            "mock": True,
            "folder": self._settings.get("folder", ""),
            "stations": len(self._stations),
            "hop": False,
        }
