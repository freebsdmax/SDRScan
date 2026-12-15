"""RTL-SDR backend speaking the rtl_tcp protocol.

rtl_tcp streams raw 8-bit IQ over TCP; demodulation happens here with numpy,
so no native rtl-sdr bindings are needed on the host.  This is what makes the
same server code run on Windows, Linux and Android (Termux + rtl_tcp).
"""
from __future__ import annotations

import asyncio
import logging
import struct
import time

import numpy as np

from ..models import SdrInfo
from .base import AudioChunk, SdrDevice

log = logging.getLogger(__name__)

OUT_SR = 16000
WFM_DEVIATION = 75_000.0      # broadcast FM deviation, Hz
DEEMPH_TAU = 50e-6            # 50 us de-emphasis (Europe/Ukraine)


class RtltcpDevice(SdrDevice):
    # rtl_tcp command ids
    CMD_SET_FREQ = 0x01
    CMD_SET_SAMPLE_RATE = 0x02
    CMD_SET_GAIN_MODE = 0x03
    CMD_SET_GAIN = 0x04
    CMD_SET_PPM = 0x05
    CMD_SET_AGC_MODE = 0x08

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
        self.ppm = ppm
        self.info = SdrInfo(
            id=dev_id,
            name=f"RTL-SDR @ {host}:{port}",
            driver="rtltcp",
            min_freq=24_000_000,
            max_freq=1_766_000_000,
            sample_rate=sample_rate,
        )
        self._reader: asyncio.StreamReader | None = None
        self._writer: asyncio.StreamWriter | None = None
        self._mode = "nfm"
        self._freq = 0
        self._deemph = 0.0
        self._decim = max(1, round(sample_rate / OUT_SR))
        # 32 KiB of IQ = 16 k complex samples (~68 ms at 240 kS/s)
        self._block = 32_768

    # -- lifecycle ------------------------------------------------------
    async def open(self) -> None:
        if self._writer is not None:
            return
        self._reader, self._writer = await asyncio.open_connection(self.host, self.port)
        header = await self._reader.readexactly(12)
        if header[:4] != b"RTL0":
            raise RuntimeError(f"not an rtl_tcp server (header={header!r})")
        await self._cmd(self.CMD_SET_SAMPLE_RATE, self.sample_rate)
        if self.gain is not None:
            await self._cmd(self.CMD_SET_GAIN_MODE, 1)
            await self._cmd(self.CMD_SET_GAIN, self.gain)
        else:
            await self._cmd(self.CMD_SET_GAIN_MODE, 0)
        if self.ppm:
            await self._cmd(self.CMD_SET_PPM, self.ppm)
        await asyncio.sleep(0.05)

    async def close(self) -> None:
        writer, self._writer = self._writer, None
        self._reader = None
        if writer is not None:
            writer.close()
            try:
                await writer.wait_closed()
            except Exception:  # noqa: BLE001
                pass

    async def _cmd(self, cmd: int, param: int) -> None:
        if self._writer is None:
            raise RuntimeError("device is not open")
        self._writer.write(struct.pack(">BI", cmd, param & 0xFFFFFFFF))
        await self._writer.drain()

    # -- tuning ---------------------------------------------------------
    async def tune(self, freq: int, mode: str) -> None:
        if mode != self._mode:
            self._deemph = 0.0
            self._mode = mode
        if freq == self._freq and self._freq:
            return
        self._freq = freq
        await self._cmd(self.CMD_SET_FREQ, freq)

    # -- audio ----------------------------------------------------------
    async def read(self) -> AudioChunk:
        if self._reader is None:
            raise RuntimeError("device is not open")
        raw = await self._reader.readexactly(self._block)
        return self._demod(raw)

    def _demod(self, raw: bytes) -> AudioChunk:
        a = np.frombuffer(raw, dtype=np.uint8).astype(np.float32)
        a = (a - 127.5) / 127.5
        iq = a[0::2] + 1j * a[1::2]
        power = float(np.mean(np.abs(iq) ** 2))
        rssi = 10.0 * np.log10(power + 1e-12)

        if self._mode == "wfm":
            # Wideband FM: instantaneous frequency, scaled to +-1 for 75 kHz.
            d = iq[1:] * np.conj(iq[:-1])
            base = np.angle(d).astype(np.float32) * (
                self.sample_rate / (2.0 * np.pi * WFM_DEVIATION)
            )
        elif self._mode == "am":
            base = np.abs(iq)
            base = base - float(np.mean(base))
        else:
            d = iq[1:] * np.conj(iq[:-1])
            base = np.angle(d).astype(np.float32) / (np.pi / 2.0)

        n = len(base) // self._decim
        if n <= 0:
            return AudioChunk(pcm=b"", rssi=float(rssi), ts=time.time())

        audio = base[: n * self._decim].reshape(n, self._decim).mean(axis=1)
        audio = audio - float(np.mean(audio))          # DC block

        if self._mode == "wfm":
            # Broadcast FM pre-emphasis is 50 us; undo it with a one-pole
            # low-pass.  The state is kept between blocks for continuity.
            alpha = 1.0 - float(np.exp(-1.0 / (OUT_SR * DEEMPH_TAU)))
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
        return AudioChunk(pcm=pcm, rssi=float(rssi), ts=time.time())
