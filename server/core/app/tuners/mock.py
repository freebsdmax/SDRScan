# SPDX-License-Identifier: GPL-3.0-or-later
"""Configurable RF emulator used for development without hardware.

WAV files from a selected folder are modulated onto virtual carriers placed
randomly inside the currently visible span.  The synthesized IQ goes through
the same DSP/demodulator as real receivers, so waterfall, click-to-tune,
scanner, recordings and wideband behave realistically.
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
from .base import SPECTRUM_BINS, AudioChunk, run_dsp_thread
from .rtltcp import RtltcpDevice

log = logging.getLogger(__name__)

AUDIO_SR = 16000.0
CHUNK_SECONDS = 0.032
MIN_RATE = 240_000
MAX_RATE = 3_200_000
DEFAULT_RATE = 240_000
_MODES = ("am", "nfm", "wfm", "usb", "lsb")
_CHANNEL_SOURCE = {"am": 9000.0, "nfm": 12500.0, "wfm": 200000.0, "usb": 3000.0, "lsb": 3000.0}
_WAV_CACHE: dict[str, tuple[float, np.ndarray]] = {}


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


def _synthetic_tone(freq: float, seconds: float = 2.0) -> np.ndarray:
    n = int(AUDIO_SR * seconds)
    t = np.arange(n, dtype=np.float32) / np.float32(AUDIO_SR)
    return (0.55 * np.sin(2.0 * np.pi * freq * t)).astype(np.float32)


class MockDevice(RtltcpDevice):
    """Configurable synthetic RF receiver fed from WAV files."""

    def __init__(self, dev_id: str = "mock0") -> None:
        super().__init__("mock", 0, dev_id=dev_id, sample_rate=DEFAULT_RATE, gain=None)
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
        self._window_center = self._freq
        self._settings: dict = {}
        self._files: list[Path] = []
        self._stations: list[dict] = []
        self._layout_counter = 0
        self._rng_np = np.random.default_rng()
        self._opened = True
        self._input_iq_scale = 1.0
        self._spectrum_power_scale = 1.0
        self._spectrum_remove_segment_dc = True
        self._spectrum_emit_every = 1
        self._spectrum_min_interval = 0.0
        self._spectrum_chunk_index = 0
        self.want_iq_cu8 = False
        self._wideband_iq = False
        self._reset_iq_state()
        self.apply_mock_settings()

    # -- configuration / stations ---------------------------------------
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

    def set_iq_recording_enabled(self, enabled: bool) -> None:
        self.want_iq_cu8 = bool(enabled)

    def set_wideband_iq_enabled(self, enabled: bool) -> None:
        self._wideband_iq = bool(enabled)

    def apply_mock_settings(self, settings: dict | None = None) -> dict:
        """Reload WAV folder, rebuild virtual stations and apply live."""
        new_settings = dict(settings) if settings is not None else config.mock_settings()
        self._settings = new_settings
        self._files = _folder_wavs(new_settings.get("folder", ""), bool(new_settings.get("subdirs", True)))
        self._layout_stations(force=True)
        log.info(
            "mock emulator: folder=%s files=%d stations=%d mode=%s snr=%.1f",
            new_settings.get("folder", "") or "—",
            len(self._files),
            len(self._stations),
            new_settings.get("modulation", "random"),
            float(new_settings.get("snr_db", 22.0)),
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
        if not cfg:
            cfg = config.mock_settings()
            self._settings = cfg
        count = max(1, min(12, int(cfg.get("stations", 4))))
        seed = int(cfg.get("seed", 0))
        if force and seed > 0:
            self._layout_counter += 1
        rng = random.Random(seed + self._layout_counter * 7919) if seed > 0 else random.Random()
        mode_setting = str(cfg.get("modulation", "random")).lower()
        snr = max(5.0, min(50.0, float(cfg.get("snr_db", 22.0))))
        span = float(self.sample_rate)
        center = int(self._window_center)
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
            audio = self._audio_for(path, i)
            freq = int(round(center + slots[i] * span))
            stations.append({
                "path": str(path) if path is not None else "",
                "name": path.name if path is not None else f"Тестовий тон {420 + 170 * (i % 5)} Гц",
                "freq": freq,
                "mode": mode,
                "snr_db": snr,
                "audio": audio,
                "pos": 0.0 if seed > 0 else rng.uniform(0.0, max(1.0, audio.size - 1)),
                "phase": 0.0,
                "carrier_phase": rng.uniform(0.0, 2.0 * math.pi),
            })
        self._stations = stations
        self._window_center = center

    def mock_status(self) -> dict:
        return {
            "active": True,
            "folder": self._settings.get("folder", ""),
            "files": len(self._files),
            "file_names": [p.name for p in self._files[:200]],
            "stations": [
                {
                    "name": st["name"],
                    "path": st["path"],
                    "freq_hz": int(st["freq"]),
                    "offset_hz": int(st["freq"] - self._freq),
                    "mode": st["mode"],
                    "snr_db": st["snr_db"],
                }
                for st in self._stations
            ],
            "window_center_hz": int(self._window_center),
            "span_hz": int(self.sample_rate),
        }

    # -- receiver interface ---------------------------------------------
    def normalize_sample_rate(self, hz: int) -> int:
        try:
            value = int(round(float(hz)))
        except (TypeError, ValueError):
            value = self.sample_rate or DEFAULT_RATE
        return max(MIN_RATE, min(MAX_RATE, value))

    def set_spectrum_bins(self, bins: int) -> None:
        bins = int(bins)
        if 128 <= bins <= 4096 and (bins & (bins - 1)) == 0:
            self.spectrum_bins = bins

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
        self.sample_rate = hz
        self.info.sample_rate = hz
        self._reset_iq_state()
        self._reset_spectrum_filters()
        self._layout_stations(force=True)
        return True

    async def open(self) -> None:
        self._opened = True
        return None

    async def close(self) -> None:
        self._opened = False
        return None

    async def tune(self, freq: int, mode: str) -> None:
        freq = int(freq)
        self._mode = str(mode or self._mode)
        span = float(self.sample_rate)
        self._freq = freq
        self._offset_hz = 0.0
        self._reset_iq_state()
        if abs(freq - int(self._window_center)) > span * 0.48 or not self._stations:
            self._window_center = freq
            self._layout_stations(force=False)
        self._reset_spectrum_filters()

    async def skip(self) -> None:
        await asyncio.sleep(0.01)

    async def drain(self, quiet: float = 0.02, budget: float = 0.08) -> int:
        return 0

    def _modulate_block(self) -> tuple[np.ndarray, float]:
        rate = float(self.sample_rate)
        n = max(256, int(round(rate * CHUNK_SECONDS)))
        sigma = 0.012
        rng = self._rng_np
        noise = rng.standard_normal(n) + 1j * rng.standard_normal(n)
        iq = (noise * (sigma / math.sqrt(2.0))).astype(np.complex64)
        t = np.arange(n, dtype=np.float64)
        t_audio = t * (AUDIO_SR / rate)
        for st in self._stations:
            offset = float(st["freq"] - self._freq)
            if abs(offset) > rate * 0.49:
                continue
            audio = st["audio"]
            length = audio.size
            if length <= 0:
                continue
            pos = st["pos"] + t_audio
            idx = np.floor(pos).astype(np.int64) % length
            frac = (pos - np.floor(pos)).astype(np.float32)
            a = audio[idx] * (1.0 - frac) + audio[(idx + 1) % length] * frac
            st["pos"] = (float(pos[-1]) + float(AUDIO_SR / rate)) % length
            mode = st["mode"]
            amp = sigma * math.sqrt(2.0) * (10.0 ** (float(st["snr_db"]) / 20.0))
            if mode == "am":
                base = (0.35 + 0.75 * a).astype(np.complex64) * np.float32(amp)
            elif mode in ("nfm", "wfm"):
                dev = 3500.0 if mode == "nfm" else 75000.0
                dphi = (2.0 * math.pi * dev / rate) * a.astype(np.float64)
                phase = st["phase"] + np.cumsum(dphi)
                base = np.exp(1j * phase).astype(np.complex64) * np.float32(amp)
                st["phase"] = float(phase[-1] % (2.0 * math.pi))
            else:
                spectrum = np.fft.fft(a.astype(np.float32))
                h = np.zeros(n, dtype=np.float32)
                h[0] = 1.0
                if n % 2 == 0:
                    h[1 : n // 2] = 2.0
                else:
                    h[1 : (n + 1) // 2] = 2.0
                analytic = np.fft.ifft(spectrum * h).astype(np.complex64)
                if mode == "lsb":
                    analytic = np.conj(analytic)
                base = analytic * np.float32(amp * 0.8)
            cphase = st["carrier_phase"] + (2.0 * math.pi * offset / rate) * t
            carrier = np.exp(1j * cphase).astype(np.complex64)
            st["carrier_phase"] = float(cphase[-1] % (2.0 * math.pi))
            iq += base * carrier
        peak = float(np.max(np.abs(iq))) if iq.size else 0.0
        if peak > 0.98:
            iq *= np.float32(0.98 / peak)
        return iq.astype(np.complex64), sigma

    async def read(self) -> AudioChunk:
        iq, sigma = await run_dsp_thread(self._modulate_block)
        chunk = self._demod_iq(iq)
        raw_iq = iq if self._wideband_iq else None
        if raw_iq is not None:
            chunk.raw_iq = raw_iq
            chunk.raw_iq_scale = 1.0
        return chunk

    def hardware_options(self) -> dict:
        return {
            "mock": True,
            "folder": self._settings.get("folder", ""),
            "stations": len(self._stations),
        }
