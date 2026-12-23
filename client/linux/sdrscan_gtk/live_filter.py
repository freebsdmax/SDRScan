# SPDX-License-Identifier: GPL-3.0-or-later
"""Streaming audio cleanup for live playback in the Spectrum tab.

The server streams 16 kHz mono PCM16.  This module applies the selected
playback filter to that stream on the client only (server recordings and
scanner logic are untouched).  Default mode is ``off``.

Mirrors ``LiveFilter.cs`` (Windows) and ``LiveFilter.kt`` (Android).
"""
from __future__ import annotations

import math
from array import array

import audio_filter as af

try:  # NumPy is required for the real-time STFT noise gate
    import numpy as _np
except Exception:  # noqa: BLE001
    _np = None

LIVE_MODES = [
    ("off", "Вимкнено"),
    ("speech", "Очищення мовлення (як в аналізі)"),
    ("voice", "Голос / рація (300–3400 Гц)"),
    ("air", "Авіа / AM (150–3500 Гц)"),
    ("fm", "FM-мовлення (30–15000 Гц)"),
    ("wide", "Широкий (20 Гц…)"),
]
LIVE_MODE_KEYS = [m[0] for m in LIVE_MODES]
LIVE_MODE_LABELS = [m[1] for m in LIVE_MODES]
LIVE_MODE_BANDS = {
    "speech": (120.0, 3700.0),
    "voice": (300.0, 3400.0),
    "air": (150.0, 3500.0),
    "fm": (30.0, 15000.0),
    "wide": (20.0, 0.0),
}
LIVE_SAMPLE_RATE = 16000
LIVE_GATE_STRENGTH = 0.6
LIMITER_KNEE = 0.75
LIMITER_CEIL = 0.95
_STFT_FRAMES_IN_PROFILE = 125  # ~1 s at hop 128
_PROFILE_UPDATE_FRAMES = 16    # ~128 ms


def normalize_live_mode(mode: str | None) -> str:
    value = str(mode or "off").strip().lower()
    return value if value in LIVE_MODE_KEYS else "off"


class LiveAudioFilter:
    """Stateful streaming filter; call :meth:`set_mode` under the caller's lock."""

    def __init__(self, mode: str = "off") -> None:
        self.mode = "off"
        self._stages: list[list] = []
        self._gate = False
        self._init_gate_state()
        self.set_mode(mode)

    def _init_gate_state(self) -> None:
        self._pending: list[float] = []
        if _np is None:
            self._nperseg = 512
            self._hop = 128
            self._np = None
            return
        self._nperseg, self._hop = af.stft_params(LIVE_SAMPLE_RATE)
        self._bins = self._nperseg // 2 + 1
        self._window = _np.asarray(af._hann(self._nperseg), dtype=_np.float64)
        self._in_hist = _np.zeros(self._nperseg)
        self._ola = _np.zeros(self._nperseg)
        self._prev_raw = _np.zeros(self._bins)
        self._ring_mags = _np.zeros((_STFT_FRAMES_IN_PROFILE, self._bins))
        self._ring_energies = _np.zeros(_STFT_FRAMES_IN_PROFILE)
        self._ring_count = 0
        self._ring_pos = 0
        self._profile_age = _PROFILE_UPDATE_FRAMES
        self._noise_profile = None
        # normalisation for Hann analysis + Hann synthesis with 75 % overlap
        norm = _np.zeros(self._hop)
        for j in range(4):
            norm += self._window[j * self._hop:(j + 1) * self._hop] ** 2
        self._norm = _np.maximum(norm, 1e-9)
        self._strength = LIVE_GATE_STRENGTH
        self._alpha = 1.0 + 2.0 * self._strength
        self._floor = max(0.02, 0.12 - 0.10 * self._strength)

    def set_mode(self, mode: str | None) -> None:
        mode = normalize_live_mode(mode)
        self.mode = mode
        self._stages = []
        self._pending = []
        if mode == "off":
            self._gate = False
            return
        hp, lp = LIVE_MODE_BANDS.get(mode, (20.0, 0.0))
        sr = float(LIVE_SAMPLE_RATE)
        limit = sr * 0.49
        if hp > 0.0 and hp < limit:
            for q in af._BUTTER_Q:
                coeffs = af._biquad_coeffs("hp", hp, sr, q)
                self._stages.append([coeffs, 0.0, 0.0])
        if lp > 0.0 and lp < limit:
            for q in af._BUTTER_Q:
                coeffs = af._biquad_coeffs("lp", lp, sr, q)
                self._stages.append([coeffs, 0.0, 0.0])
        # restart the noise profile every time the mode is (re)selected
        self._init_gate_state()
        self._gate = mode == "speech" and _np is not None

    def _run_biquads_np(self, x):
        for stage in self._stages:
            b0, b1, b2, a1, a2 = stage[0]
            s1, s2 = stage[1], stage[2]
            vals = x.tolist()
            out = [0.0] * len(vals)
            for i, v in enumerate(vals):
                y = b0 * v + s1
                s1 = b1 * v - a1 * y + s2
                s2 = b2 * v - a2 * y
                out[i] = y
            stage[1], stage[2] = s1, s2
            x = _np.asarray(out, dtype=_np.float64)
        return x

    def _run_biquads_pure(self, samples: list[float]) -> list[float]:
        for stage in self._stages:
            b0, b1, b2, a1, a2 = stage[0]
            s1, s2 = stage[1], stage[2]
            out = []
            append = out.append
            for v in samples:
                y = b0 * v + s1
                s1 = b1 * v - a1 * y + s2
                s2 = b2 * v - a2 * y
                append(y)
            stage[1], stage[2] = s1, s2
            samples = out
        return samples

    def _update_noise_profile(self) -> None:
        n = self._ring_count
        rows = self._ring_mags[:n] if n < _STFT_FRAMES_IN_PROFILE else self._ring_mags
        energies = self._ring_energies[:n] if n < _STFT_FRAMES_IN_PROFILE else self._ring_energies
        energies = [float(v) for v in energies]
        max_energy = max(energies) if energies else 0.0
        if max_energy <= 1e-12:
            active = list(range(n))
        else:
            threshold = max(1e-12, max_energy * 1e-10)
            active = [i for i in range(n) if energies[i] > threshold] or list(range(n))
        n_active = len(active)
        count = max(3, int(math.ceil(n_active * 0.25))) if n_active >= 8 else max(1, n_active // 5 or 1)
        count = max(1, min(count, n_active))
        quiet = sorted(active, key=lambda i: (energies[i], i))[:count]
        self._noise_profile = _np.median(rows[quiet], axis=0)
        self._profile_age = 0

    def _gate_chunk(self, x):
        outs = []
        for value in x.tolist():
            self._pending.append(float(value))
            while len(self._pending) >= self._hop:
                block = _np.asarray(self._pending[:self._hop], dtype=_np.float64)
                del self._pending[:self._hop]
                n = self._nperseg
                self._in_hist[:-self._hop] = self._in_hist[self._hop:]
                self._in_hist[-self._hop:] = block
                frame = self._in_hist * self._window
                spec = _np.fft.rfft(frame, n=n)
                mag = _np.abs(spec)
                ring_pos = self._ring_pos
                self._ring_mags[ring_pos] = mag
                self._ring_energies[ring_pos] = float(_np.sum(mag[2:] * mag[2:]))
                self._ring_pos = (ring_pos + 1) % _STFT_FRAMES_IN_PROFILE
                self._ring_count = min(_STFT_FRAMES_IN_PROFILE, self._ring_count + 1)
                self._profile_age += 1
                if self._ring_count >= 4 and (self._noise_profile is None
                                              or self._profile_age >= _PROFILE_UPDATE_FRAMES):
                    self._update_noise_profile()
                noise = self._noise_profile if self._noise_profile is not None else 0.0
                raw = _np.clip((mag - self._alpha * noise) / _np.maximum(mag, 1e-12), 0.0, 1.0)
                def freq3(values):
                    p = _np.pad(values, (1, 1), mode="edge")
                    return p[:-2] + p[1:-1] + p[2:]
                smooth = _np.clip((freq3(self._prev_raw) + 2.0 * freq3(raw)) / 9.0,
                                  self._floor, 1.0)
                self._prev_raw = raw
                y_frame = _np.fft.irfft(spec * smooth, n=n) * self._window
                self._ola += y_frame
                outs.append(self._ola[:self._hop] / self._norm)
                self._ola[:-self._hop] = self._ola[self._hop:]
                self._ola[-self._hop:] = 0.0
        if not outs:
            return _np.empty(0, dtype=_np.float64)
        return _np.concatenate(outs)

    @staticmethod
    def _limit_np(x):
        knee = LIMITER_KNEE
        ceil_ = LIMITER_CEIL
        span = ceil_ - knee
        a = _np.abs(x)
        over = a > knee
        if bool(_np.any(over)):
            compressed = knee + span * _np.tanh((a[over] - knee) / span)
            x[over] = _np.where(x[over] < 0, -compressed, compressed)
        return x

    def process_pcm16(self, pcm: bytes) -> bytes:
        if self.mode == "off" or not pcm:
            return pcm
        if _np is None:
            samples = array("h")
            samples.frombytes(pcm[: len(pcm) - (len(pcm) % 2)])
            floats = [v / 32768.0 for v in samples]
            floats = self._run_biquads_pure(floats)
            out = array("h")
            for v in floats:
                if v > LIMITER_KNEE:
                    v = LIMITER_KNEE + (LIMITER_CEIL - LIMITER_KNEE) * math.tanh(
                        (v - LIMITER_KNEE) / (LIMITER_CEIL - LIMITER_KNEE))
                elif v < -LIMITER_KNEE:
                    v = -(LIMITER_KNEE + (LIMITER_CEIL - LIMITER_KNEE) * math.tanh(
                        (-v - LIMITER_KNEE) / (LIMITER_CEIL - LIMITER_KNEE)))
                v = max(-0.999969, min(0.999969, v))
                out.append(int(round(v * 32767.0)))
            return out.tobytes()
        x = _np.frombuffer(pcm[: len(pcm) - (len(pcm) % 2)], dtype="<i2").astype(_np.float64) / 32768.0
        x = self._run_biquads_np(x)
        if self._gate and len(x):
            x = self._gate_chunk(x)
            if len(x) == 0:
                return b""
        if len(x):
            x = self._limit_np(x)
            x = _np.clip(x, -0.999969, 0.999969)
        return _np.rint(x * 32767.0).astype("<i2").tobytes()


def create_live_filter(mode: str = "off") -> LiveAudioFilter:
    return LiveAudioFilter(mode)


__all__ = [
    "LIVE_MODES",
    "LIVE_MODE_KEYS",
    "LIVE_MODE_LABELS",
    "LIVE_MODE_BANDS",
    "LIVE_SAMPLE_RATE",
    "LiveAudioFilter",
    "create_live_filter",
    "normalize_live_mode",
]
