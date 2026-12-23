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
    ("custom", "Користувацький…"),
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
_AGC_BLOCK = 320               # 20 ms
_AGC_ATTACK = math.exp(-0.02 / 0.02)
_AGC_RELEASE = math.exp(-0.02 / 0.25)


def normalize_live_mode(mode: str | None) -> str:
    value = str(mode or "off").strip().lower()
    return value if value in LIVE_MODE_KEYS else "off"


def default_live_custom_settings() -> dict:
    """Neutral custom filter: selecting Custom changes nothing until configured."""
    return af.normalize_settings({
        "bypass": False,
        "preset": "custom",
        "highpass_hz": 0.0,
        "lowpass_hz": 0.0,
        "notch50": False,
        "notch60": False,
        "tone_notch": False,
        "tone_notch_hz": 3200.0,
        "tone_notch_q": 30.0,
        "denoise": False,
        "denoise_strength": 0.6,
        "agc": False,
        "agc_target_db": -16.0,
        "normalize": False,
        "declick": False,
        "eq": [0.0] * len(af.EQ_FREQS),
    })


def normalize_live_custom_settings(settings: dict | None) -> dict:
    """Sanitise saved custom live settings; migrate an untouched analysis default copy."""
    if not isinstance(settings, dict):
        return default_live_custom_settings()
    s = af.normalize_settings(settings)
    untouched_default = (
        s["preset"] == "custom"
        and abs(s["highpass_hz"] - 120.0) < 0.01
        and abs(s["lowpass_hz"] - 3700.0) < 0.01
        and s["denoise"]
        and abs(s["denoise_strength"] - 0.6) < 0.01
        and s["normalize"]
        and not s["notch50"] and not s["notch60"] and not s["tone_notch"]
        and not s["declick"] and not s["agc"]
        and all(abs(float(v)) < 0.01 for v in s["eq"])
    )
    return default_live_custom_settings() if untouched_default else s


class LiveAudioFilter:
    """Stateful streaming filter; call :meth:`set_mode` under the caller's lock."""

    def __init__(self, mode: str = "off", custom_settings: dict | None = None) -> None:
        self.mode = "off"
        self._custom = normalize_live_custom_settings(custom_settings)
        self._stages: list[list] = []
        self._gate = False
        self._gate_strength = LIVE_GATE_STRENGTH
        self._declick_on = False
        self._agc_on = False
        self._agc_target = 10.0 ** (-16.0 / 20.0)
        self._custom_bypass = False
        self._dc_prev2 = 0.0
        self._dc_prev1 = 0.0
        self._dc_ema = 0.001
        self._agc_pos = 0
        self._agc_sum = 0.0
        self._agc_from = 1.0
        self._agc_to = 1.0
        self._init_gate_state()
        self.set_mode(mode)

    def set_custom_settings(self, settings: dict | None) -> None:
        self._custom = normalize_live_custom_settings(settings)
        if self.mode == "custom":
            self.set_mode("custom")

    def custom_settings(self) -> dict:
        return af.normalize_settings(self._custom)

    def _init_gate_state(self) -> None:
        self._pending: list[float] = []
        if _np is None:
            self._nperseg = 512
            self._hop = 128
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
        norm = _np.zeros(self._hop)
        for j in range(4):
            norm += self._window[j * self._hop:(j + 1) * self._hop] ** 2
        self._norm = _np.maximum(norm, 1e-9)
        strength = max(0.0, min(1.0, float(self._gate_strength)))
        self._alpha = 1.0 + 2.0 * strength
        self._floor = max(0.02, 0.12 - 0.10 * strength)

    def _reset_stream_state(self) -> None:
        self._pending = []
        self._dc_prev2 = 0.0
        self._dc_prev1 = 0.0
        self._dc_ema = 0.001
        self._agc_pos = 0
        self._agc_sum = 0.0
        self._agc_from = 1.0
        self._agc_to = 1.0

    def set_mode(self, mode: str | None, custom_settings: dict | None = None) -> None:
        if custom_settings is not None:
            self._custom = normalize_live_custom_settings(custom_settings)
        mode = normalize_live_mode(mode)
        self.mode = mode
        self._stages = []
        self._declick_on = False
        self._agc_on = False
        self._custom_bypass = False
        if mode == "off":
            self._gate = False
            self._reset_stream_state()
            return
        sr = float(LIVE_SAMPLE_RATE)
        limit = sr * 0.49
        if mode == "custom":
            s = self._custom
            self._custom_bypass = bool(s.get("bypass"))
            stages = af._filter_stages(s, sr)
            for kind, f0, q, gain_db in stages:
                coeffs = af._biquad_coeffs(kind, f0, sr, q, gain_db)
                self._stages.append([coeffs, 0.0, 0.0])
            self._declick_on = bool(s.get("declick"))
            self._gate = bool(s.get("denoise")) and _np is not None
            self._gate_strength = float(s.get("denoise_strength", 0.6))
            self._agc_on = bool(s.get("agc"))
            self._agc_target = 10.0 ** (float(s.get("agc_target_db", -16.0)) / 20.0)
            self._reset_stream_state()
            self._init_gate_state()
            return
        hp, lp = LIVE_MODE_BANDS.get(mode, (20.0, 0.0))
        if hp > 0.0 and hp < limit:
            for q in af._BUTTER_Q:
                self._stages.append([af._biquad_coeffs("hp", hp, sr, q), 0.0, 0.0])
        if lp > 0.0 and lp < limit:
            for q in af._BUTTER_Q:
                self._stages.append([af._biquad_coeffs("lp", lp, sr, q), 0.0, 0.0])
        self._gate_strength = LIVE_GATE_STRENGTH
        self._reset_stream_state()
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

    def _declick_chunk_np(self, x):
        outs = [0.0] * len(x)
        vals = x.tolist()
        for i, v in enumerate(vals):
            center = self._dc_prev1
            d2 = center - 0.5 * (self._dc_prev2 + v)
            threshold = max(0.03, 6.0 * 1.4826 * self._dc_ema)
            if abs(d2) > threshold:
                outs[i] = 0.5 * (self._dc_prev2 + v)
            else:
                outs[i] = center
                self._dc_ema = self._dc_ema * 0.98 + abs(d2) * 0.02
            self._dc_prev2 = center
            self._dc_prev1 = v
        return _np.asarray(outs, dtype=_np.float64)

    def _agc_chunk_np(self, x):
        outs = [0.0] * len(x)
        vals = x.tolist()
        for i, v in enumerate(vals):
            frac = (self._agc_pos + 0.5) / _AGC_BLOCK
            gain = self._agc_from + (self._agc_to - self._agc_from) * frac
            outs[i] = v * gain
            self._agc_sum += v * v
            self._agc_pos += 1
            if self._agc_pos >= _AGC_BLOCK:
                rms = math.sqrt(self._agc_sum / _AGC_BLOCK)
                desired = self._agc_target / max(rms, 1e-9)
                desired = max(0.05, min(50.0, desired))
                coef = _AGC_ATTACK if desired < self._agc_to else _AGC_RELEASE
                new_gain = coef * self._agc_to + (1.0 - coef) * desired
                self._agc_from = self._agc_to
                self._agc_to = new_gain
                self._agc_pos = 0
                self._agc_sum = 0.0
        return _np.asarray(outs, dtype=_np.float64)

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
        if self.mode == "off" or (self.mode == "custom" and self._custom_bypass) or not pcm:
            return pcm
        if (self.mode == "custom" and not self._stages and not self._declick_on
                and not self._gate and not self._agc_on):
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
        if self.mode == "custom" and self._declick_on and len(x):
            x = self._declick_chunk_np(x)
        x = self._run_biquads_np(x)
        if self._gate and len(x):
            x = self._gate_chunk(x)
            if len(x) == 0:
                return b""
        if self.mode == "custom" and self._agc_on and len(x):
            x = self._agc_chunk_np(x)
        if len(x):
            x = self._limit_np(x)
            x = _np.clip(x, -0.999969, 0.999969)
        return _np.rint(x * 32767.0).astype("<i2").tobytes()


def create_live_filter(mode: str = "off", custom_settings: dict | None = None) -> LiveAudioFilter:
    return LiveAudioFilter(mode, custom_settings)


__all__ = [
    "LIVE_MODES",
    "LIVE_MODE_KEYS",
    "LIVE_MODE_LABELS",
    "LIVE_MODE_BANDS",
    "LIVE_SAMPLE_RATE",
    "LiveAudioFilter",
    "create_live_filter",
    "default_live_custom_settings",
    "normalize_live_custom_settings",
    "normalize_live_mode",
]
