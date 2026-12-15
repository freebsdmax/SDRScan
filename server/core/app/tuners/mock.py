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
from .base import AudioChunk, SdrDevice

SR = 16000
CHUNK = SR // 10  # 100 ms audio blocks


class MockDevice(SdrDevice):
    def __init__(self, dev_id: str = "mock0") -> None:
        self.info = SdrInfo(
            id=dev_id,
            name="Mock SDR (demo)",
            driver="mock",
            min_freq=24_000_000,
            max_freq=1_700_000_000,
            sample_rate=SR,
        )
        self._freq = 145_500_000
        self._mode = "nfm"
        self._phase = 0.0

    async def open(self) -> None:
        return None

    async def close(self) -> None:
        return None

    async def tune(self, freq: int, mode: str) -> None:
        self._freq = freq
        self._mode = mode

    def _busy(self) -> bool:
        slot = int(time.time() // 5)
        return ((self._freq // 12_500) + slot) % 4 == 0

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

        return AudioChunk(pcm=bytes(buf), rssi=rssi, ts=time.time())
