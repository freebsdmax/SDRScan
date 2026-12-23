# SPDX-License-Identifier: GPL-3.0-or-later
"""Offline playback filters for WAV recordings (GTK client).

Pure DSP module shared by the Linux analysis tab; mirrors the Windows
(``AudioFilter.cs``) and Android (``AudioFilter.kt``) implementations.  NumPy
is used when available and a pure-Python fallback keeps the client working on
a bare PyGObject install.

Signal chain (all stages optional, ``bypass`` skips everything):
    de-click -> DC removal -> 4th-order high-pass / low-pass -> mains notches
    (50/60 Hz + harmonics) -> narrow tone notch -> 10-band EQ -> STFT noise
    gate -> AGC + soft limiter -> peak normalisation (-1 dBFS).

The settings dictionary is JSON-serialisable and shared by every client::

    {
      "bypass": false, "preset": "custom", "highpass_hz": 120.0, "lowpass_hz": 3700.0,
      "notch50": false, "notch60": false,
      "tone_notch": false, "tone_notch_hz": 3200.0, "tone_notch_q": 30.0,
      "denoise": true, "denoise_strength": 0.6,
      "agc": false, "agc_target_db": -16.0, "normalize": true,
      "declick": false, "eq": [0, 0, 0, 0, 0, 0, 0, 0, 0, 0]
    }
"""
from __future__ import annotations

import math
from array import array

import analysis

try:  # optional acceleration
    import numpy as _np
except Exception:  # noqa: BLE001
    _np = None

TWO_PI = 2.0 * math.pi

# key, UI label, high-pass Hz, low-pass Hz (None = keep custom values)
PRESETS = [
    ("wide", "Широкий (20 Гц…)", 20.0, 0.0),
    ("voice", "Голос / рація (300–3400 Гц)", 300.0, 3400.0),
    ("air", "Авіа / AM (150–3500 Гц)", 150.0, 3500.0),
    ("fm", "FM-мовлення (30–15000 Гц)", 30.0, 15000.0),
    ("custom", "Власний", None, None),
]
PRESET_KEYS = [p[0] for p in PRESETS]
EQ_FREQS = [31.0, 62.0, 125.0, 250.0, 500.0, 1000.0, 2000.0, 4000.0, 8000.0, 16000.0]
EQ_LABELS = ["31", "62", "125", "250", "500", "1k", "2k", "4k", "8k", "16k"]
EQ_MAX_DB = 12.0
NORMALIZE_PEAK = 0.891  # -1 dBFS
AGC_MIN_GAIN = 0.05
AGC_MAX_GAIN = 50.0
LIMITER_KNEE = 0.75
LIMITER_CEIL = 0.95
# 4th-order Butterworth = two biquads with these Qs
_BUTTER_Q = (0.541196100146197, 1.306562964876377)
_NOTCH_Q_MAINS = 20.0
_EQ_Q = 1.41
_DECLICK_MIN_THRESHOLD = 0.03


def default_settings() -> dict:
    return normalize_settings({})


def normalize_settings(data: dict | None) -> dict:
    """Return a sanitised copy of *data* with every filter key present."""
    raw = dict(data or {})
    eq_raw = raw.get("eq")
    eq = [0.0] * len(EQ_FREQS)
    if isinstance(eq_raw, (list, tuple)):
        for i in range(min(len(eq), len(eq_raw))):
            try:
                value = float(eq_raw[i])
            except (TypeError, ValueError):
                value = 0.0
            eq[i] = max(-EQ_MAX_DB, min(EQ_MAX_DB, value)) if math.isfinite(value) else 0.0

    def num(key: str, default: float, lo: float, hi: float) -> float:
        try:
            value = float(raw.get(key, default))
        except (TypeError, ValueError):
            value = default
        if not math.isfinite(value):
            value = default
        return max(lo, min(hi, value))

    preset = str(raw.get("preset") or "custom").lower()
    if preset not in PRESET_KEYS:
        preset = "custom"
    return {
        "bypass": bool(raw.get("bypass", False)),
        "preset": preset,
        "highpass_hz": num("highpass_hz", 120.0, 0.0, 20000.0),
        "lowpass_hz": num("lowpass_hz", 3700.0, 0.0, 22000.0),
        "notch50": bool(raw.get("notch50", False)),
        "notch60": bool(raw.get("notch60", False)),
        "tone_notch": bool(raw.get("tone_notch", False)),
        "tone_notch_hz": num("tone_notch_hz", 3200.0, 10.0, 22000.0),
        "tone_notch_q": num("tone_notch_q", 30.0, 1.0, 200.0),
        "denoise": bool(raw.get("denoise", True)),
        "denoise_strength": num("denoise_strength", 0.6, 0.0, 1.0),
        "agc": bool(raw.get("agc", False)),
        "agc_target_db": num("agc_target_db", -16.0, -40.0, -3.0),
        "normalize": bool(raw.get("normalize", True)),
        "declick": bool(raw.get("declick", False)),
        "eq": eq,
    }


def preset_band(preset: str) -> tuple[float, float] | None:
    for key, _label, hp, lp in PRESETS:
        if key == preset and hp is not None and lp is not None:
            return float(hp), float(lp)
    return None


def is_active(settings: dict) -> bool:
    """True when the chain would modify the signal (not bypassed)."""
    return not bool(settings.get("bypass", False))


def declick_threshold_for(x) -> float:
    if len(x) < 3:
        return _DECLICK_MIN_THRESHOLD
    if _np is not None:
        arr = _np.asarray(x, dtype=_np.float64)
        d2 = _np.abs(arr[1:-1] - 0.5 * (arr[:-2] + arr[2:]))
        sigma = 1.4826 * float(_np.median(d2)) if d2.size else 0.0
    else:
        d2 = [abs(x[i] - 0.5 * (x[i - 1] + x[i + 1])) for i in range(1, len(x) - 1)]
        sigma = 1.4826 * _median(d2)
    return max(_DECLICK_MIN_THRESHOLD, 6.0 * sigma)


def _median(values: list[float]) -> float:
    if not values:
        return 0.0
    ordered = sorted(values)
    mid = len(ordered) // 2
    if len(ordered) % 2:
        return float(ordered[mid])
    return 0.5 * (float(ordered[mid - 1]) + float(ordered[mid]))


def _declick(x, threshold: float | None = None) -> tuple[object, int]:
    """Replace isolated impulse runs by linear interpolation between neighbours."""
    n = len(x)
    if n < 5:
        return x, 0
    if _np is not None:
        arr = _np.array(x, dtype=_np.float64, copy=True)
        if threshold is None:
            threshold = declick_threshold_for(arr)
        d2 = _np.zeros(n)
        d2[1:-1] = _np.abs(arr[1:-1] - 0.5 * (arr[:-2] + arr[2:]))
        marks = d2 > threshold
        if not marks.any():
            return arr, 0
        dil = marks.copy()
        dil[1:] |= marks[:-1]
        dil[:-1] |= marks[1:]
        idx = _np.flatnonzero(dil)
        runs = 0
        # group consecutive indices into impulse runs
        breaks = _np.flatnonzero(_np.diff(idx) > 1)
        starts = [int(idx[0])] + [int(idx[b + 1]) for b in breaks]
        ends = [int(idx[b]) for b in breaks] + [int(idx[-1])]
        for a, b in zip(starts, ends):
            runs += 1
            left = a - 1
            right = b + 1
            if left >= 0 and right < n:
                xl = arr[left]
                xr = arr[right]
                step = (xr - xl) / float(right - left)
                arr[a:b + 1] = xl + step * (a - left + _np.arange(b - a + 1))
            elif left >= 0:
                arr[a:b + 1] = arr[left]
            elif right < n:
                arr[a:b + 1] = arr[right]
            else:
                arr[a:b + 1] = 0.0
        return arr, runs
    vals = [float(v) for v in x]
    if threshold is None:
        threshold = declick_threshold_for(vals)
    marks = [False] * n
    for i in range(1, n - 1):
        if abs(vals[i] - 0.5 * (vals[i - 1] + vals[i + 1])) > threshold:
            marks[i] = True
    if not any(marks):
        return vals, 0
    dil = marks[:]
    for i in range(n):
        if marks[i]:
            if i > 0:
                dil[i - 1] = True
            if i + 1 < n:
                dil[i + 1] = True
    runs = 0
    i = 0
    while i < n:
        if not dil[i]:
            i += 1
            continue
        a = i
        while i + 1 < n and dil[i + 1]:
            i += 1
        b = i
        runs += 1
        left, right = a - 1, b + 1
        if left >= 0 and right < n:
            xl, xr = vals[left], vals[right]
            for k in range(a, b + 1):
                vals[k] = xl + (xr - xl) * (k - left) / float(right - left)
        elif left >= 0:
            for k in range(a, b + 1):
                vals[k] = vals[left]
        elif right < n:
            for k in range(a, b + 1):
                vals[k] = vals[right]
        else:
            for k in range(a, b + 1):
                vals[k] = 0.0
        i += 1
    return vals, runs


# --------------------------------------------------------------------------
# biquads (RBJ cookbook), direct form II transposed
# --------------------------------------------------------------------------
def _biquad_coeffs(kind: str, f0: float, sr: float, q: float, gain_db: float = 0.0):
    w0 = TWO_PI * f0 / sr
    cosw = math.cos(w0)
    sinw = math.sin(w0)
    if kind == "hp":
        alpha = sinw / (2.0 * q)
        b0 = (1.0 + cosw) * 0.5
        b1 = -(1.0 + cosw)
        b2 = (1.0 + cosw) * 0.5
        a0 = 1.0 + alpha
        a1 = -2.0 * cosw
        a2 = 1.0 - alpha
    elif kind == "lp":
        alpha = sinw / (2.0 * q)
        b0 = (1.0 - cosw) * 0.5
        b1 = 1.0 - cosw
        b2 = (1.0 - cosw) * 0.5
        a0 = 1.0 + alpha
        a1 = -2.0 * cosw
        a2 = 1.0 - alpha
    elif kind == "notch":
        alpha = sinw / (2.0 * q)
        b0 = 1.0
        b1 = -2.0 * cosw
        b2 = 1.0
        a0 = 1.0 + alpha
        a1 = -2.0 * cosw
        a2 = 1.0 - alpha
    elif kind == "peak":
        a_lin = 10.0 ** (gain_db / 40.0)
        alpha = sinw / (2.0 * _EQ_Q)
        b0 = 1.0 + alpha * a_lin
        b1 = -2.0 * cosw
        b2 = 1.0 - alpha * a_lin
        a0 = 1.0 + alpha / a_lin
        a1 = -2.0 * cosw
        a2 = 1.0 - alpha / a_lin
    else:
        raise ValueError(kind)
    return (b0 / a0, b1 / a0, b2 / a0, a1 / a0, a2 / a0)


def _apply_biquad(x, coeffs):
    b0, b1, b2, a1, a2 = coeffs
    if _np is not None:
        arr = _np.asarray(x, dtype=_np.float64)
        out = _np.empty_like(arr)
        s1 = s2 = 0.0
        # Python loop over numpy scalars is slower than plain floats; use .tolist()
        vals = arr.tolist()
        res = [0.0] * len(vals)
        for i, v in enumerate(vals):
            y = b0 * v + s1
            s1 = b1 * v - a1 * y + s2
            s2 = b2 * v - a2 * y
            res[i] = y
        out[:] = res
        return out
    res = []
    append = res.append
    s1 = s2 = 0.0
    for v in x:
        y = b0 * v + s1
        s1 = b1 * v - a1 * y + s2
        s2 = b2 * v - a2 * y
        append(y)
    return res


def _apply_biquads(x, stages: list[tuple[str, float, float, float]], sr: float):
    for kind, f0, q, gain_db in stages:
        x = _apply_biquad(x, _biquad_coeffs(kind, f0, sr, q, gain_db))
    return x


def _filter_stages(settings: dict, sr: float) -> list[tuple[str, float, float, float]]:
    stages: list[tuple[str, float, float, float]] = []
    nyq_limit = sr * 0.49
    hp = float(settings.get("highpass_hz") or 0.0)
    if hp > 0.0 and hp < nyq_limit:
        for q in _BUTTER_Q:
            stages.append(("hp", hp, q, 0.0))
    lp = float(settings.get("lowpass_hz") or 0.0)
    if lp > 0.0 and lp < nyq_limit:
        for q in _BUTTER_Q:
            stages.append(("lp", lp, q, 0.0))
    if settings.get("notch50"):
        for harmonic in (1, 2, 3, 4):
            f = 50.0 * harmonic
            if f < nyq_limit:
                stages.append(("notch", f, _NOTCH_Q_MAINS, 0.0))
                stages.append(("notch", f, _NOTCH_Q_MAINS, 0.0))
    if settings.get("notch60"):
        for harmonic in (1, 2, 3, 4):
            f = 60.0 * harmonic
            if f < nyq_limit:
                stages.append(("notch", f, _NOTCH_Q_MAINS, 0.0))
                stages.append(("notch", f, _NOTCH_Q_MAINS, 0.0))
    if settings.get("tone_notch"):
        f = float(settings.get("tone_notch_hz") or 0.0)
        q = float(settings.get("tone_notch_q") or 30.0)
        if f >= 10.0 and f < nyq_limit:
            q = max(1.0, min(200.0, q))
            stages.append(("notch", f, q, 0.0))
            stages.append(("notch", f, q, 0.0))
    eq = settings.get("eq") or []
    for freq, gain in zip(EQ_FREQS, eq):
        if abs(gain) >= 0.05 and freq < nyq_limit:
            stages.append(("peak", freq, _EQ_Q, float(gain)))
    return stages


# --------------------------------------------------------------------------
# STFT noise gate
# --------------------------------------------------------------------------
def stft_params(sr: float) -> tuple[int, int]:
    target = int(round(sr * 0.032))
    nperseg = 128
    while nperseg < target and nperseg < 1024:
        nperseg *= 2
    nperseg = max(128, min(1024, nperseg))
    step = nperseg // 4
    return nperseg, max(1, step)


def _hann(nperseg: int) -> list[float]:
    denom = max(1, nperseg - 1)
    return [0.5 - 0.5 * math.cos(TWO_PI * i / denom) for i in range(nperseg)]


def _fft_radix2(re: list[float], im: list[float]) -> None:
    analysis._fft_inplace(re, im)  # forward, e^{-j...}


def _ifft_radix2(re: list[float], im: list[float]) -> None:
    n = len(re)
    _fft_radix2(im, re)  # swap real/imag = conjugate trick
    inv = 1.0 / n
    for i in range(n):
        re[i] *= inv
        im[i] *= -inv


def _stft_magnitudes(x, sr: float):
    """Return (magnitudes, nperseg, hop) for Hann STFT frames.

    Magnitudes are shaped (frames, bins) with numpy, or a list of lists in the
    pure-Python fallback.  Frames are centred on original sample ``m * hop``.
    """
    nperseg, hop = stft_params(sr)
    window = _hann(nperseg)
    if _np is not None:
        arr = _np.asarray(x, dtype=_np.float64)
        pad = nperseg // 2
        padded = _np.concatenate((_np.zeros(pad), arr, _np.zeros(pad)))
        if len(padded) < nperseg:
            padded = _np.pad(padded, (0, nperseg - len(padded)))
        nframes = 1 + (len(padded) - nperseg) // hop
        idx = _np.arange(nperseg, dtype=_np.int64)[None, :] + (
            _np.arange(nframes, dtype=_np.int64) * hop
        )[:, None]
        frames = padded[idx] * _np.asarray(window, dtype=_np.float64)[None, :]
        mags = _np.abs(_np.fft.rfft(frames, n=nperseg, axis=1))
        return mags, nperseg, hop
    vals = [float(v) for v in x]
    pad = nperseg // 2
    padded = [0.0] * pad + vals + [0.0] * pad
    if len(padded) < nperseg:
        padded += [0.0] * (nperseg - len(padded))
    nframes = 1 + (len(padded) - nperseg) // hop
    bins = nperseg // 2 + 1
    mags: list[list[float]] = []
    for m in range(nframes):
        start = m * hop
        re = [padded[start + i] * window[i] for i in range(nperseg)]
        im = [0.0] * nperseg
        _fft_radix2(re, im)
        mags.append([math.hypot(re[k], im[k]) for k in range(bins)])
    return mags, nperseg, hop


def _frame_energies(mags):
    """Frame energy without DC/Hann-leakage bins (constant/silence frames are ignored)."""
    if _np is not None:
        if mags.shape[1] <= 2:
            return _np.zeros(mags.shape[0])
        ac = mags[:, 2:]
        return _np.sum(ac * ac, axis=1)
    return [sum(v * v for v in row[2:]) for row in mags]


def _active_noise_frames(energies: list[float]) -> list[int]:
    """Frame indices that are not digital silence (energy > -100 dB of the peak)."""
    n = len(energies)
    if n == 0:
        return []
    max_energy = max(energies)
    if max_energy <= 1e-12:
        return list(range(n))
    threshold = max(1e-12, max_energy * 1e-10)
    active = [i for i in range(n) if energies[i] > threshold]
    return active or list(range(n))


def estimate_noise_profile(mags, nperseg: int) -> list[float]:
    """Automatic profile: median of the quietest quarter of non-silent frames."""
    nframes = len(mags)
    bins = nperseg // 2 + 1
    if nframes <= 0:
        return [0.0] * bins
    energies = [float(v) for v in _frame_energies(mags)]
    active = _active_noise_frames(energies)
    n_active = len(active)
    count = max(3, int(math.ceil(n_active * 0.25))) if n_active >= 8 else max(1, n_active // 5 or 1)
    count = max(1, min(count, n_active))
    quiet = sorted(active, key=lambda i: (energies[i], i))[:count]
    if _np is not None:
        return [float(v) for v in _np.median(mags[quiet], axis=0)]
    profile = []
    for b in range(bins):
        profile.append(_median([mags[m][b] for m in quiet]))
    return profile


def capture_noise_profile(samples, sr: float, start_s: float | None = None,
                          end_s: float | None = None) -> list[float]:
    """Capture a noise profile from [start_s, end_s] or quietest frames."""
    mags, nperseg, hop = _stft_magnitudes(samples, sr)
    nframes = len(mags)
    bins = nperseg // 2 + 1
    if nframes == 0:
        return [0.0] * bins
    has_range = (start_s is not None and end_s is not None
                 and math.isfinite(start_s) and math.isfinite(end_s)
                 and end_s - start_s > 0.01)
    if not has_range:
        return estimate_noise_profile(mags, nperseg)
    lo = int(math.floor(max(0.0, start_s) * sr))
    hi = int(math.ceil(end_s * sr))
    frames = [m for m in range(nframes) if lo <= m * hop <= hi]
    if not frames:
        frames = [max(0, min(nframes - 1, int(round(max(0.0, start_s) * sr / hop))))]
    energies = [float(v) for v in _frame_energies(mags)]
    max_energy = max(energies) if energies else 0.0
    if max_energy > 1e-12:
        threshold = max(1e-12, max_energy * 1e-10)
        active_selected = [m for m in frames if energies[m] > threshold]
        if active_selected:
            frames = active_selected
    if _np is not None:
        return [float(v) for v in _np.median(mags[frames], axis=0)]
    profile = []
    for b in range(bins):
        profile.append(_median([mags[m][b] for m in frames]))
    return profile


def _denoise(x, sr: float, strength: float, noise_profile):
    nperseg, hop = stft_params(sr)
    window = _hann(nperseg)
    bins = nperseg // 2 + 1
    alpha = 1.0 + 2.0 * max(0.0, min(1.0, strength))
    floor = max(0.02, 0.12 - 0.10 * max(0.0, min(1.0, strength)))

    if _np is not None:
        arr = _np.asarray(x, dtype=_np.float64)
        pad = nperseg // 2
        padded = _np.concatenate((_np.zeros(pad), arr, _np.zeros(pad)))
        if len(padded) < nperseg:
            padded = _np.pad(padded, (0, nperseg - len(padded)))
        nframes = 1 + (len(padded) - nperseg) // hop
        idx = _np.arange(nperseg, dtype=_np.int64)[None, :] + (
            _np.arange(nframes, dtype=_np.int64) * hop
        )[:, None]
        w = _np.asarray(window, dtype=_np.float64)
        frames = padded[idx] * w[None, :]
        spec = _np.fft.rfft(frames, n=nperseg, axis=1)
        mag = _np.abs(spec)
        if noise_profile is not None and len(noise_profile) == bins:
            noise_mag = _np.asarray(noise_profile, dtype=_np.float64)
        else:
            noise_mag = _np.asarray(estimate_noise_profile(mag, nperseg), dtype=_np.float64)
        gain = _np.maximum(0.0, (mag - alpha * noise_mag[None, :]) / _np.maximum(mag, 1e-12))
        gain = _np.clip(gain, 0.0, 1.0)
        padded_gain = _np.pad(gain, ((1, 1), (1, 1)), mode="edge")
        smooth = _np.zeros_like(gain)
        for dy in range(3):
            for dx in range(3):
                smooth += padded_gain[dy:dy + gain.shape[0], dx:dx + gain.shape[1]]
        smooth = _np.clip(smooth / 9.0, floor, 1.0)
        y_frames = _np.fft.irfft(spec * smooth, n=nperseg, axis=1) * w[None, :]
        out = _np.zeros(len(padded))
        wsum = _np.zeros(len(padded))
        w2 = w * w
        for m in range(nframes):
            start = m * hop
            out[start:start + nperseg] += y_frames[m]
            wsum[start:start + nperseg] += w2
        y = out / _np.maximum(wsum, 1e-9)
        return y[pad:pad + len(arr)]

    # pure-Python fallback -------------------------------------------------
    vals = [float(v) for v in x]
    pad = nperseg // 2
    padded = [0.0] * pad + vals + [0.0] * pad
    if len(padded) < nperseg:
        padded += [0.0] * (nperseg - len(padded))
    nframes = 1 + (len(padded) - nperseg) // hop
    frames_spec: list[tuple[list[float], list[float]]] = []
    mags: list[list[float]] = []
    for m in range(nframes):
        start = m * hop
        re = [padded[start + i] * window[i] for i in range(nperseg)]
        im = [0.0] * nperseg
        _fft_radix2(re, im)
        frames_spec.append((re[:bins], im[:bins]))
        mags.append([math.hypot(re[k], im[k]) for k in range(bins)])
    if noise_profile is not None and len(noise_profile) == bins:
        noise_mag = [float(v) for v in noise_profile]
    else:
        noise_mag = estimate_noise_profile(mags, nperseg)
    gains: list[list[float]] = []
    for m in range(nframes):
        row = []
        for k in range(bins):
            mg = mags[m][k]
            g = max(0.0, (mg - alpha * noise_mag[k]) / max(mg, 1e-12))
            row.append(min(1.0, g))
        gains.append(row)
    out = [0.0] * len(padded)
    wsum = [0.0] * len(padded)
    w2 = [v * v for v in window]
    for m in range(nframes):
        row = gains[m]
        nrow = [0.0] * bins
        for k in range(bins):
            g = row[k]
            for dy in (-1, 0, 1):
                mm = m + dy
                if mm < 0:
                    mm = 0
                elif mm >= nframes:
                    mm = nframes - 1
                for dx in (-1, 0, 1):
                    kk = k + dx
                    if kk < 0:
                        kk = 0
                    elif kk >= bins:
                        kk = bins - 1
                    g += gains[mm][kk]
            # subtract self counted once? loop sums 9 values including self once
            nrow[k] = max(floor, min(1.0, (g - row[k]) / 9.0))
        re_full = [0.0] * nperseg
        im_full = [0.0] * nperseg
        for k in range(bins):
            re_k, im_k = frames_spec[m]
            g = nrow[k]
            re_full[k] = re_k[k] * g
            im_full[k] = im_k[k] * g
            if k != 0 and k != nperseg // 2:
                re_full[nperseg - k] = re_k[k] * g
                im_full[nperseg - k] = -im_k[k] * g
        _ifft_radix2(re_full, im_full)
        start = m * hop
        for i in range(nperseg):
            v = re_full[i] * window[i]
            out[start + i] += v
            wsum[start + i] += w2[i]
    y = [out[i] / max(wsum[i], 1e-9) for i in range(len(padded))]
    return y[pad:pad + len(vals)]


# --------------------------------------------------------------------------
# dynamics
# --------------------------------------------------------------------------
def _agc(x, sr: float, target_db: float):
    target = 10.0 ** (target_db / 20.0)
    n = len(x)
    if n == 0:
        return x, 0
    block = max(1, int(round(sr * 0.02)))
    nb = (n + block - 1) // block
    if _np is not None:
        arr = _np.asarray(x, dtype=_np.float64)
        desired = _np.empty(nb)
        for b in range(nb):
            seg = arr[b * block:(b + 1) * block]
            rms = float(_np.sqrt(_np.mean(seg * seg))) if len(seg) else 0.0
            g = target / max(rms, 1e-9)
            desired[b] = min(AGC_MAX_GAIN, max(AGC_MIN_GAIN, g))
        gains = _np.empty(nb)
        g = float(desired[0])
        dt = block / float(sr)
        attack = math.exp(-dt / 0.02)
        release = math.exp(-dt / 0.25)
        for b in range(nb):
            coef = attack if desired[b] < g else release
            g = coef * g + (1.0 - coef) * float(desired[b])
            gains[b] = g
        centers = (_np.arange(nb) + 0.5) * block
        sample_gain = _np.interp(_np.arange(n), centers, gains)
        y = arr * sample_gain
        a = _np.abs(y)
        over = a > LIMITER_KNEE
        limited = int(_np.count_nonzero(over))
        if limited:
            span = LIMITER_CEIL - LIMITER_KNEE
            compressed = LIMITER_KNEE + span * _np.tanh((a[over] - LIMITER_KNEE) / span)
            y[over] = _np.sign(y[over]) * compressed
        return y, limited
    vals = [float(v) for v in x]
    desired_list = []
    for b in range(nb):
        seg = vals[b * block:(b + 1) * block]
        rms = math.sqrt(sum(v * v for v in seg) / len(seg)) if seg else 0.0
        g = target / max(rms, 1e-9)
        desired_list.append(min(AGC_MAX_GAIN, max(AGC_MIN_GAIN, g)))
    gains = []
    g = desired_list[0]
    dt = block / float(sr)
    attack = math.exp(-dt / 0.02)
    release = math.exp(-dt / 0.25)
    for d in desired_list:
        coef = attack if d < g else release
        g = coef * g + (1.0 - coef) * d
        gains.append(g)
    out = [0.0] * n
    limited = 0
    span = LIMITER_CEIL - LIMITER_KNEE
    for i in range(n):
        pos = i / float(block) - 0.5
        b0 = int(math.floor(pos))
        frac = pos - b0
        g0 = gains[max(0, min(nb - 1, b0))]
        g1 = gains[max(0, min(nb - 1, b0 + 1))]
        v = vals[i] * (g0 + (g1 - g0) * frac)
        a = abs(v)
        if a > LIMITER_KNEE:
            limited += 1
            comp = LIMITER_KNEE + span * math.tanh((a - LIMITER_KNEE) / span)
            v = math.copysign(comp, v)
        out[i] = v
    return out, limited


# --------------------------------------------------------------------------
# main entry point
# --------------------------------------------------------------------------
def process(samples, sr: float, settings: dict | None, noise_profile=None):
    """Filter float samples in [-1, 1]; returns ``(output, metrics)``."""
    settings = normalize_settings(settings)
    x = samples
    if _np is not None:
        x = _np.array(x, dtype=_np.float64, copy=True)
        n = int(x.size)
        in_peak = float(_np.max(_np.abs(x))) if n else 0.0
        in_rms = float(_np.sqrt(_np.mean(x * x))) if n else 0.0
    else:
        x = [float(v) for v in x]
        n = len(x)
        in_peak = max((abs(v) for v in x), default=0.0)
        in_rms = math.sqrt(sum(v * v for v in x) / n) if n else 0.0
    metrics = {
        "active": False,
        "clicks": 0,
        "limited": 0,
        "clipped_out": 0,
        "peak_in_db": 20.0 * math.log10(in_peak + 1e-9),
        "rms_in_db": 20.0 * math.log10(in_rms + 1e-9),
        "peak_out_db": 20.0 * math.log10(in_peak + 1e-9),
        "rms_out_db": 20.0 * math.log10(in_rms + 1e-9),
    }
    if settings["bypass"] or n == 0:
        return x, metrics

    metrics["active"] = True
    if settings["declick"]:
        x, clicks = _declick(x)
        metrics["clicks"] = clicks

    # DC block
    if _np is not None:
        x = x - float(_np.mean(x))
    else:
        mean = sum(x) / n
        x = [v - mean for v in x]

    stages = _filter_stages(settings, sr)
    if stages:
        x = _apply_biquads(x, stages, float(sr))

    if settings["denoise"]:
        x = _denoise(x, sr, settings["denoise_strength"], noise_profile)

    limited = 0
    if settings["agc"]:
        x, limited = _agc(x, sr, settings["agc_target_db"])
    metrics["limited"] = limited

    if settings["normalize"]:
        if _np is not None:
            peak = float(_np.max(_np.abs(x)))
            if peak > 1e-9:
                x = x * (NORMALIZE_PEAK / peak)
        else:
            peak = max((abs(v) for v in x), default=0.0)
            if peak > 1e-9:
                scale = NORMALIZE_PEAK / peak
                x = [v * scale for v in x]

    if _np is not None:
        out_peak = float(_np.max(_np.abs(x)))
        clipped = int(_np.count_nonzero(_np.abs(x) > 1.0))
        out_rms = float(_np.sqrt(_np.mean(x * x)))
        if clipped:
            x = _np.clip(x, -0.999969, 0.999969)
    else:
        out_peak = max((abs(v) for v in x), default=0.0)
        clipped = sum(1 for v in x if abs(v) > 1.0)
        out_rms = math.sqrt(sum(v * v for v in x) / n)
        if clipped:
            x = [max(-0.999969, min(0.999969, v)) for v in x]
    metrics["clipped_out"] = clipped
    metrics["peak_out_db"] = 20.0 * math.log10(out_peak + 1e-9)
    metrics["rms_out_db"] = 20.0 * math.log10(out_rms + 1e-9)
    return x, metrics


def pcm16_to_float(samples) -> list[float] | object:
    if _np is not None:
        return _np.asarray(samples, dtype=_np.float64) / 32768.0
    return [float(v) / 32768.0 for v in samples]


def float_to_pcm16(samples) -> array:
    out = array("h")
    if _np is not None:
        arr = _np.asarray(samples, dtype=_np.float64)
        pcm = _np.rint(_np.clip(arr, -0.999969, 0.999969) * 32767.0)
        out.frombytes(_np.clip(pcm, -32768, 32767).astype("<i2").tobytes())
        return out
    for v in samples:
        v = max(-0.999969, min(0.999969, float(v)))
        out.append(int(round(v * 32767.0)))
    return out


def process_pcm16(samples, sr: float, settings: dict | None, noise_profile=None):
    """Filter PCM16 samples; returns ``(array('h'), metrics)``."""
    settings = normalize_settings(settings)
    clip_in = sum(1 for v in samples if v >= 32767 or v <= -32768)
    if settings["bypass"]:
        out = array("h", samples)
        floats = pcm16_to_float(samples)
        _out, metrics = process(floats, sr, settings, noise_profile)
        metrics["clip_in"] = clip_in
        return out, metrics
    floats = pcm16_to_float(samples)
    filtered, metrics = process(floats, sr, settings, noise_profile)
    metrics["clip_in"] = clip_in
    return float_to_pcm16(filtered), metrics


# --------------------------------------------------------------------------
# averaged spectrum for the "before / after" strip
# --------------------------------------------------------------------------
def compute_average_spectrum(samples, sr: float, points: int = 256) -> list[float]:
    """Mean power spectrum in dBFS (``points`` linear bins from 0 to Nyquist)."""
    points = max(2, int(points))
    if _np is not None:
        arr = _np.asarray(samples, dtype=_np.float64)
    else:
        arr = [float(v) for v in samples]
    n = len(arr)
    if n == 0:
        return [-120.0] * points
    fft_size = 1024
    if n < fft_size:
        fft_size = 32
        while fft_size < n and fft_size < 1024:
            fft_size *= 2
    hop = max(1, fft_size // 2)
    window = _hann(fft_size)
    cg = max(1.0, sum(window))
    if _np is not None:
        w = _np.asarray(window, dtype=_np.float64)
        nframes = 1 + max(0, (n - fft_size + hop - 1) // hop) if n > fft_size else 1
        power = _np.zeros(fft_size // 2 + 1)
        for m in range(nframes):
            start = m * hop
            frame = _np.zeros(fft_size)
            piece = arr[start:start + fft_size]
            frame[:len(piece)] = piece
            spec = _np.fft.rfft(frame * w)
            mag = _np.abs(spec) * (2.0 / cg)
            power += mag * mag
        power /= max(1, nframes)
        bins = fft_size // 2 + 1
        out = []
        for x in range(points):
            k0 = int(math.floor(x * bins / points))
            k1 = max(k0 + 1, int(math.ceil((x + 1) * bins / points)))
            k0 = min(bins - 1, max(0, k0))
            k1 = min(bins, max(k0 + 1, k1))
            p = float(_np.max(power[k0:k1]))
            out.append(10.0 * math.log10(p + 1e-12))
        return out
    nframes = 1 + max(0, (n - fft_size + hop - 1) // hop) if n > fft_size else 1
    bins = fft_size // 2 + 1
    power = [0.0] * bins
    for m in range(nframes):
        start = m * hop
        re = [0.0] * fft_size
        im = [0.0] * fft_size
        lo = max(0, -start)
        hi = min(fft_size, n - start)
        for i in range(max(0, lo), hi):
            re[i] = arr[start + i] * window[i]
        _fft_radix2(re, im)
        for k in range(bins):
            mag = math.hypot(re[k], im[k]) * (2.0 / cg)
            power[k] += mag * mag
    for k in range(bins):
        power[k] /= max(1, nframes)
    out = []
    for x in range(points):
        k0 = int(math.floor(x * bins / points))
        k1 = int(math.ceil((x + 1) * bins / points))
        k0 = min(bins - 1, max(0, k0))
        k1 = min(bins, max(k0 + 1, k1))
        p = max(power[k0:k1])
        out.append(10.0 * math.log10(p + 1e-12))
    return out


def capture_noise_profile_pcm16(samples, sr: float, start_s: float | None = None,
                                end_s: float | None = None) -> list[float]:
    return capture_noise_profile(pcm16_to_float(samples), sr, start_s, end_s)


def compute_average_spectrum_pcm16(samples, sr: float, points: int = 256) -> list[float]:
    return compute_average_spectrum(pcm16_to_float(samples), sr, points)


__all__ = [
    "AGC_MAX_GAIN",
    "AGC_MIN_GAIN",
    "EQ_FREQS",
    "EQ_LABELS",
    "EQ_MAX_DB",
    "NORMALIZE_PEAK",
    "PRESETS",
    "PRESET_KEYS",
    "capture_noise_profile",
    "capture_noise_profile_pcm16",
    "compute_average_spectrum",
    "compute_average_spectrum_pcm16",
    "default_settings",
    "float_to_pcm16",
    "is_active",
    "normalize_settings",
    "pcm16_to_float",
    "preset_band",
    "process",
    "process_pcm16",
    "stft_params",
]
