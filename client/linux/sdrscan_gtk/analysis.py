# SPDX-License-Identifier: GPL-3.0-or-later
"""Local audio (WAV) analysis helpers for the GTK4 client.

Everything here is independent of GTK so it can be unit-tested on any
platform.  NumPy is used when it is importable (the Linux server venv has it)
and a pure-Python fallback keeps the client working on a bare PyGObject
install.
"""
from __future__ import annotations

import math
import wave
from array import array
from dataclasses import dataclass
from pathlib import Path

try:  # optional acceleration
    import numpy as _np
except Exception:  # noqa: BLE001
    _np = None

SPEC_LO_DB = -95.0
SPEC_HI_DB = -5.0
SPEC_DB_RANGE = SPEC_HI_DB - SPEC_LO_DB


def build_palette() -> list[tuple[int, int, int]]:
    stops = [
        (0, (6, 10, 26)), (55, (14, 44, 116)), (105, (0, 132, 205)),
        (150, (30, 200, 160)), (190, (240, 220, 60)), (225, (255, 112, 22)),
        (248, (255, 255, 255)), (255, (255, 255, 255)),
    ]
    out: list[tuple[int, int, int]] = []
    for v in range(256):
        i = 1
        while i < len(stops) - 1 and stops[i][0] < v:
            i += 1
        pa, ca = stops[i - 1]
        pb, cb = stops[i]
        span = max(1, pb - pa)
        t = min(1.0, max(0.0, (v - pa) / span))
        out.append(tuple(int(round(ca[k] + (cb[k] - ca[k]) * t)) for k in range(3)))
    return out


PALETTE = build_palette()


def build_lut(contrast: float, offset: float) -> list[int]:
    """Same display LUT as the live spectrum paint: value -> palette index."""
    out: list[int] = []
    for i in range(256):
        value = (i / 255.0 - offset) * contrast
        value = min(1.0, max(0.0, value))
        out.append(int(round(value * 255.0)))
    return out


def format_time(seconds: float) -> str:
    if seconds < 0 or not math.isfinite(seconds):
        seconds = 0.0
    total = int(seconds)
    minutes = total // 60
    secs = seconds - minutes * 60
    return f"{minutes}:{secs:04.1f}"


@dataclass
class WavSamples:
    samples: array
    sample_rate: int
    channels: int
    duration_s: float
    peak_db: float
    rms_db: float


def read_wav_pcm16(path: str | Path) -> WavSamples:
    """Read a PCM16 WAV file and mix it down to mono (like the Windows client)."""
    with wave.open(str(path), "rb") as reader:
        channels = reader.getnchannels()
        width = reader.getsampwidth()
        rate = reader.getframerate()
        frames = reader.getnframes()
        if reader.getcomptype() != "NONE" or width != 2:
            raise ValueError(
                f"очікується WAV PCM 16 біт (формат {reader.getcomptype()}, "
                f"{width * 8} біт)"
            )
        raw = reader.readframes(frames)
    usable = (len(raw) // (2 * channels)) * (2 * channels)
    raw = raw[:usable]
    data = array("h")
    data.frombytes(raw)
    if _np is not None:
        values = _np.frombuffer(raw, dtype="<i2")
        if values.size:
            values = values.reshape(-1, channels)
            if channels > 1:
                mono_np = values.astype(_np.int32).sum(axis=1) // channels
                mono_np = mono_np.astype(_np.int16)
            else:
                mono_np = values[:, 0]
            samples = array("h")
            samples.frombytes(mono_np.astype("<i2").tobytes())
            peak = float(_np.max(_np.abs(mono_np.astype(_np.float64))) / 32768.0) if mono_np.size else 0.0
            rms = float(_np.sqrt(_np.mean((mono_np.astype(_np.float64) / 32768.0) ** 2))) if mono_np.size else 0.0
        else:
            samples = array("h")
            peak = rms = 0.0
    else:
        if channels > 1:
            frames_n = len(data) // channels
            mono = array("h", [0]) * frames_n
            for c in range(channels):
                channel = data[c::channels]
                for i in range(frames_n):
                    mono[i] += channel[i] // channels
            samples = mono
        else:
            samples = data
        peak = 0.0
        sum_sq = 0.0
        for s in samples:
            v = abs(s / 32768.0)
            if v > peak:
                peak = v
            sum_sq += v * v
        rms = math.sqrt(sum_sq / max(1, len(samples)))
    duration = len(samples) / float(rate) if rate > 0 else 0.0
    peak_db = 20.0 * math.log10(peak + 1e-9)
    rms_db = 20.0 * math.log10(rms + 1e-9)
    return WavSamples(
        samples=samples,
        sample_rate=rate,
        channels=channels,
        duration_s=duration,
        peak_db=peak_db,
        rms_db=rms_db,
    )


def _clamp_range(start: int, end: int, total: int) -> tuple[int, int]:
    if end < 0 or end > total:
        end = total
    if start < 0:
        start = 0
    if start >= end:
        start = max(0, end - 1)
    return start, end


def waveform_columns(
    samples, width: int, start_sample: int = 0, end_sample: int = -1
) -> list[tuple[float, float]]:
    """Per-pixel (min, max) waveform columns normalised to [-1, 1]."""
    n = len(samples)
    if width <= 0:
        return []
    if n == 0:
        return [(0.0, 0.0)] * width
    start, end = _clamp_range(int(start_sample), int(end_sample), n)
    span = max(1, end - start)
    out: list[tuple[float, float]] = []
    if _np is not None:
        arr = _np.asarray(samples, dtype=_np.float64) / 32768.0
        for x in range(width):
            a = start + (x * span) // width
            b = start + ((x + 1) * span) // width
            if b <= a:
                b = min(end, a + 1)
            if a >= end or a >= b:
                out.append(out[-1] if out else (0.0, 0.0))
                continue
            chunk = arr[a:b]
            out.append((float(chunk.min()), float(chunk.max())))
        return out

    for x in range(width):
        a = start + (x * span) // width
        b = start + ((x + 1) * span) // width
        if b <= a:
            b = min(end, a + 1)
        if a >= end or a >= b:
            out.append(out[-1] if out else (0.0, 0.0))
            continue
        chunk = samples[a:b]
        out.append((min(chunk) / 32768.0, max(chunk) / 32768.0))
    return out


def _fft_inplace(re: list[float], im: list[float]) -> None:
    """Iterative radix-2 FFT (pure Python fallback)."""
    n = len(re)
    j = 0
    for i in range(1, n):
        bit = n >> 1
        while j & bit:
            j ^= bit
            bit >>= 1
        j ^= bit
        if i < j:
            re[i], re[j] = re[j], re[i]
            im[i], im[j] = im[j], im[i]
    length = 2
    while length <= n:
        angle = -2.0 * math.pi / length
        wlen_re = math.cos(angle)
        wlen_im = math.sin(angle)
        half = length // 2
        for i in range(0, n, length):
            w_re = 1.0
            w_im = 0.0
            for k in range(i, i + half):
                u_re = re[k]
                u_im = im[k]
                v_re = re[k + half] * w_re - im[k + half] * w_im
                v_im = re[k + half] * w_im + im[k + half] * w_re
                re[k] = u_re + v_re
                im[k] = u_im + v_im
                re[k + half] = u_re - v_re
                im[k + half] = u_im - v_im
                next_re = w_re * wlen_re - w_im * wlen_im
                w_im = w_re * wlen_im + w_im * wlen_re
                w_re = next_re
        length <<= 1


def _row_bins(height: int, half_bins: int) -> list[tuple[int, int]]:
    rows: list[tuple[int, int]] = []
    for y in range(height):
        f_high = (height - y) / float(height) * half_bins
        f_low = (height - y - 1) / float(height) * half_bins
        k0 = int(math.floor(f_low))
        k1 = int(math.ceil(f_high)) - 1
        if k1 < k0:
            k1 = k0
        k0 = min(max(k0, 0), half_bins - 1)
        k1 = min(max(k1, 0), half_bins - 1)
        rows.append((k0, k1))
    return rows


def build_spectrogram(
    samples,
    fft_size: int,
    width: int,
    height: int,
    start_sample: int = 0,
    end_sample: int = -1,
) -> bytes:
    """Raw 0..255 spectrogram indices, row-major, row 0 = highest frequency."""
    if width <= 0 or height <= 0:
        return b""
    if fft_size <= 0 or (fft_size & (fft_size - 1)) != 0:
        fft_size = 1024
    n = len(samples)
    if n == 0:
        return bytes(width * height)
    start, end = _clamp_range(int(start_sample), int(end_sample), n)
    span = max(1, end - start)
    hop = max(1, span // width)
    half_bins = fft_size // 2
    rows = _row_bins(height, half_bins)

    if _np is not None:
        arr = _np.asarray(samples, dtype=_np.float64) / 32768.0
        window = 0.5 - 0.5 * _np.cos(2.0 * _np.pi * _np.arange(fft_size) / max(1, fft_size - 1))
        cg = max(1.0, float(window.sum()))
        positions = start + _np.arange(width, dtype=_np.int64) * hop - (fft_size // 2)
        idx = positions[:, None] + _np.arange(fft_size, dtype=_np.int64)[None, :]
        valid = (idx >= 0) & (idx < n)
        clipped = _np.clip(idx, 0, max(0, n - 1))
        frames = arr[clipped] * window[None, :]
        frames = _np.where(valid, frames, 0.0)
        spectrum = _np.fft.rfft(frames, n=fft_size, axis=1)[:, :half_bins]
        mag = _np.abs(spectrum) * (2.0 / cg)
        out = bytearray(width * height)
        db_scale = 255.0 / SPEC_DB_RANGE
        for y, (k0, k1) in enumerate(rows):
            peak = mag[:, k0:k1 + 1].max(axis=1)
            db = 20.0 * _np.log10(peak + 1e-12)
            sv = _np.rint((db - SPEC_LO_DB) * db_scale)
            sv = _np.clip(sv, 0, 255).astype(_np.uint8)
            out[y * width:(y + 1) * width] = sv.tobytes()
        return bytes(out)

    window_py = [
        0.5 - 0.5 * math.cos(2.0 * math.pi * i / max(1, fft_size - 1))
        for i in range(fft_size)
    ]
    cg = max(1.0, sum(window_py))
    out_rows = [bytearray(width) for _ in range(height)]
    db_scale = 255.0 / SPEC_DB_RANGE
    for x in range(width):
        frame_start = start + x * hop - (fft_size // 2)
        re = [0.0] * fft_size
        im = [0.0] * fft_size
        lo = max(0, -frame_start)
        hi = min(fft_size, n - frame_start)
        for i in range(lo, hi):
            re[i] = samples[frame_start + i] / 32768.0 * window_py[i]
        _fft_inplace(re, im)
        for y, (k0, k1) in enumerate(rows):
            best = 0.0
            for k in range(k0, k1 + 1):
                magnitude = re[k] * re[k] + im[k] * im[k]
                if magnitude > best:
                    best = magnitude
            amp = 2.0 * math.sqrt(best) / cg
            db = 20.0 * math.log10(amp + 1e-12)
            sv = int(round((db - SPEC_LO_DB) * db_scale))
            out_rows[y][x] = 0 if sv < 0 else (255 if sv > 255 else sv)
    return b"".join(bytes(row) for row in out_rows)


def spectrogram_to_bgrx(raw: bytes, width: int, height: int, lut: list[int], palette=None) -> bytes:
    """Convert raw spectrogram indices into premultiplied-free BGRX pixels."""
    if palette is None:
        palette = PALETTE
    if width <= 0 or height <= 0:
        return b""
    count = width * height
    data = raw[:count]
    if _np is not None:
        arr = _np.frombuffer(data, dtype=_np.uint8)
        mapped = _np.asarray(lut, dtype=_np.uint8)[arr]
        pal = _np.asarray(palette, dtype=_np.uint8)
        rgb = pal[mapped]
        out = _np.empty((count, 4), dtype=_np.uint8)
        out[:, 0] = rgb[:, 2]
        out[:, 1] = rgb[:, 1]
        out[:, 2] = rgb[:, 0]
        out[:, 3] = 255
        return out.tobytes()
    out = bytearray(count * 4)
    for i in range(count):
        value = data[i] if i < len(data) else 0
        r, g, b = palette[lut[value]]
        o = i * 4
        out[o] = b
        out[o + 1] = g
        out[o + 2] = r
        out[o + 3] = 255
    return bytes(out)


__all__ = [
    "PALETTE",
    "WavSamples",
    "build_lut",
    "build_palette",
    "build_spectrogram",
    "format_time",
    "read_wav_pcm16",
    "spectrogram_to_bgrx",
    "waveform_columns",
]
