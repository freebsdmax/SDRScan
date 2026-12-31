# SPDX-License-Identifier: GPL-3.0-or-later
"""Synthetic SDR used for development without hardware.

It simulates a squelch-opened carrier on roughly every fourth frequency
slot, rotating every five seconds, so the scanner has something to find.
"""
from __future__ import annotations

import asyncio
import math
import random
import struct
import time

from ..models import SdrInfo
from .base import (
    SPECTRUM_BINS,
    SPECTRUM_HI_DB,
    SPECTRUM_LO_DB,
    AudioChunk,
    SdrDevice,
)

SR = 16000
CHUNK = SR // 10  # 100 ms audio blocks
SPECTRUM_SPAN = 240_000.0  # fake panorama width so the waterfall works in demo mode


class MockDevice(SdrDevice):
    def __init__(self, dev_id: str = "mock0") -> None:
        self.info = SdrInfo(
            id=dev_id,
            name="Mock SDR (demo)",
            driver="mock",
            min_freq=24_000_000,
            max_freq=1_700_000_000,
            sample_rate=240_000,
            tuner="mock",
            max_sample_rate=3_200_000,
        )
        self._freq = 145_500_000
        self._mode = "nfm"
        self._phase = 0.0
        self.spectrum_bins = SPECTRUM_BINS
        self.spectrum_span = SPECTRUM_SPAN
        self.bandwidth_hz: int | None = None
        self._offset_hz = 0.0
        self.waterfall_avg = 2
        self.waterfall_flatten = False

    def set_offset(self, hz: float) -> bool:
        try:
            self._offset_hz = float(hz)
        except (TypeError, ValueError):
            return False
        return True

    async def skip(self) -> None:
        await asyncio.sleep(0.1)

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
        hz = int(hz)
        if 240_000 <= hz <= 3_200_000:
            self.spectrum_span = float(hz)
            self.info.sample_rate = hz
            return True
        return False

    async def open(self) -> None:
        return None

    async def close(self) -> None:
        return None

    async def tune(self, freq: int, mode: str) -> None:
        self._freq = freq
        self._mode = mode
        self._offset_hz = 0.0

    def _busy(self) -> bool:
        slot = int(time.time() // 5)
        return ((self._freq // 12_500) + slot) % 4 == 0

    def _spectrum(self, active: bool) -> bytes:
        bins = self.spectrum_bins
        lo, hi = SPECTRUM_LO_DB, SPECTRUM_HI_DB
        slot = self._freq // 12_500
        # the simulated carrier sits somewhere off-centre so clicking the
        # waterfall to tune to it makes sense
        offset_hz = ((slot % 7) - 3) * 25_000.0
        peak_pos = bins / 2.0 + offset_hz / self.spectrum_span * bins
        peak_db = 24.0 if active else 1.0
        out = bytearray(bins)
        for i in range(bins):
            # values are dB above the noise floor (SPECTRUM_LO_DB..SPECTRUM_HI_DB)
            db = random.uniform(0.0, 4.0) - 5.0 * abs(i - bins / 2.0) / (bins / 2.0)
            d = abs(i - peak_pos)
            if active and d < 16:
                db = max(db, peak_db - (d * d) * 0.3)
            elif d < 2:
                db = max(db, 2.0 - d * 2.0)
            scaled = (db - lo) / (hi - lo)
            out[i] = max(0, min(255, int(scaled * 255.0)))
        return bytes(out)

    async def read(self) -> AudioChunk:
        await asyncio.sleep(0.1)
        active = self._busy()
        amp = 0.28 if active else 0.008
        rssi = (-53.0 if active else -79.0) + random.uniform(-1.5, 1.5)
        tone = 400 + (self._freq // 12_500) % 900
        step = 2.0 * math.pi * tone / SR

        buf = bytearray(CHUNK * 2)
        for i in range(CHUNK):
            self._phase += step
            v = amp * math.sin(self._phase) + random.uniform(-0.01, 0.01)
            v = max(-1.0, min(1.0, v))
            struct.pack_into("<h", buf, i * 2, int(v * 32767))

        spectrum = self._spectrum(active)
        return AudioChunk(
            pcm=bytes(buf),
            rssi=rssi,
            ts=time.time(),
            spectrum=spectrum,
            spectrum_bins=len(spectrum),
            spectrum_span_hz=self.spectrum_span,
            noise_db=-79.0,
        )
