# SPDX-License-Identifier: GPL-3.0-or-later
"""Offline check of the wideband-FM demodulator (no radio needed)."""
from __future__ import annotations

import sys

import numpy as np

sys.path.insert(0, r"D:\sdrscan\server\core")
from app.tuners.rtltcp import RtltcpDevice  # noqa: E402


def make_iq(rate: int, deviation: float, tone_hz: float, seconds: float) -> bytes:
    t = np.arange(int(rate * seconds), dtype=np.float64) / rate
    audio = 0.8 * np.sin(2.0 * np.pi * tone_hz * t)
    phase = (2.0 * np.pi * deviation / rate) * np.cumsum(audio)
    iq = np.exp(1j * phase)
    raw = np.empty(iq.size * 2, dtype=np.uint8)
    raw[0::2] = np.clip(np.round(iq.real * 127.5 + 127.5), 0, 255)
    raw[1::2] = np.clip(np.round(iq.imag * 127.5 + 127.5), 0, 255)
    return raw.tobytes()


def demodulate(mode: str, deviation: float) -> np.ndarray:
    rate = 240_000
    raw = make_iq(rate, deviation, 1000.0, 1.0)
    device = RtltcpDevice("127.0.0.1", 1234, sample_rate=rate)
    device._mode = mode
    chunks = []
    for offset in range(0, len(raw), 32768):
        block = raw[offset:offset + 32768]
        if len(block) < 32768:
            break
        chunks.append(device._demod(block).pcm)
    return np.frombuffer(b"".join(chunks), dtype=np.int16).astype(np.float32)


for mode, deviation in (("wfm", 75_000.0), ("nfm", 2_500.0)):
    audio = demodulate(mode, deviation)
    rms = float(np.sqrt(np.mean(audio * audio))) if len(audio) else 0.0
    peak = int(np.max(np.abs(audio))) if len(audio) else 0
    window = audio[:16384] * np.hanning(min(16384, len(audio)))
    spectrum = np.abs(np.fft.rfft(window))
    freqs = np.fft.rfftfreq(len(window), 1.0 / 16000.0)
    top = int(np.argmax(spectrum))
    print(
        f"{mode}: samples={len(audio)} rms={rms:7.1f} peak={peak:5d} "
        f"dominant={freqs[top]:7.1f} Hz"
    )
