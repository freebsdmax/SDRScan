# SPDX-License-Identifier: GPL-3.0-or-later
"""Android SDRplay RSP receiver backed by the glibc bridge helper.

``sdrplay_apiService`` and ``libsdrplay_api.so`` are glibc ARM64 binaries and
cannot be loaded into the bionic Python process.  The Kotlin USB layer starts
one small glibc helper per attached RSP (see ``UsbSdr.kt`` /
``android-usb/sdrplay/bridge.c``); this module is the local TCP client for that
helper.  It reuses the RTL-SDR DSP/waterfall code from :mod:`rtltcp`, but the
helper streams full 16-bit planar IQ instead of 8-bit rtl_tcp data and handles
SDRplay-specific tuning rules (2.0-3.2 MS/s, 0-50 dB gain).
"""
from __future__ import annotations

import asyncio
import contextlib
import logging
import math
import struct
import time

import numpy as np

from ..models import SdrInfo
from .base import AudioChunk
from .rtltcp import RtltcpDevice

log = logging.getLogger(__name__)

SDRPLAY_BRIDGE_MIN_RATE = 2_000_000
SDRPLAY_BRIDGE_MAX_RATE = 3_200_000
_SDRPLAY_BRIDGE_FULL_SCALE = 32768.0

_HELLO = struct.Struct("<8sIIIII64s")
_HELLO_MAGIC = b"SDRPB1\0\0"
_FRAME = struct.Struct("<4sIII")
_FRAME_MAGIC = b"SPQ1"
_FRAME_FLAG_RESET = 1
_CMD = struct.Struct("<II")

_CMD_SET_FREQ = 1
_CMD_SET_RATE = 2
_CMD_SET_GAIN_MODE = 3
_CMD_SET_GAIN = 4
_CMD_SET_PPM = 5


class SdrplayBridgeDevice(RtltcpDevice):
    """SDRplay RSP exposed by the Android glibc helper process."""

    def __init__(
        self,
        host: str,
        port: int,
        dev_id: str = "sdrplay0",
        sample_rate: int = 2_400_000,
        gain: int | None = None,
        ppm: float = 0.0,
    ) -> None:
        rate = max(SDRPLAY_BRIDGE_MIN_RATE, min(SDRPLAY_BRIDGE_MAX_RATE, int(sample_rate or 2_400_000)))
        super().__init__(
            host,
            port,
            dev_id=dev_id,
            sample_rate=rate,
            gain=gain,
        )
        self.host = host
        self.port = int(port)
        self._rtl_endpoint = f"{host}:{port}"  # compatibility with older watcher code
        self._ppm = float(ppm or 0.0)
        self.info = SdrInfo(
            id=dev_id,
            name="SDRplay RSP",
            driver="sdrplay",
            min_freq=10_000,
            max_freq=2_000_000_000,
            sample_rate=rate,
            tuner="SDRplay RSP",
            max_sample_rate=SDRPLAY_BRIDGE_MAX_RATE,
            gain_db=round(gain / 10.0, 1) if gain is not None else None,
        )
        self.max_sample_rate = SDRPLAY_BRIDGE_MAX_RATE
        self.min_sample_rate = SDRPLAY_BRIDGE_MIN_RATE
        self._block_samples = self._calc_block_samples(rate)
        self._block = self._block_samples * 2
        self._acc_i = bytearray()
        self._acc_q = bytearray()
        self._acc_samples = 0
        self._serial = ""

    # -- helpers ---------------------------------------------------------
    @staticmethod
    def _calc_block_samples(rate: int) -> int:
        return max(16_384, int(round(rate * 0.068)))

    def _reset_accumulator(self) -> None:
        self._acc_i.clear()
        self._acc_q.clear()
        self._acc_samples = 0

    def _reset_stream_state(self) -> None:
        self._iq_tail = np.zeros(0, dtype=np.complex64)
        self._decim_tail = np.zeros(0, dtype=np.complex64)
        self._mix_phase = 0.0
        self._reset_spectrum_filters()
        self._reset_accumulator()

    async def _bridge_cmd(self, cmd: int, value: int) -> None:
        writer = self._writer
        if writer is None:
            raise RuntimeError("device is not open")
        writer.write(_CMD.pack(int(cmd), int(value) & 0xFFFFFFFF))
        await asyncio.wait_for(writer.drain(), timeout=2.0)

    async def _read_frame(self, timeout: float) -> tuple[int, int, int, bytes]:
        reader = self._reader
        if reader is None:
            raise ConnectionError("device is not open")
        try:
            header = await asyncio.wait_for(reader.readexactly(_FRAME.size), timeout=timeout)
            magic, count, flags, seq = _FRAME.unpack(header)
            if magic != _FRAME_MAGIC:
                raise ConnectionError("SDRplay bridge framing error")
            if count == 0 or count > 1_048_576:
                raise ConnectionError("SDRplay bridge invalid frame size")
            payload = await asyncio.wait_for(reader.readexactly(int(count) * 4), timeout=timeout)
        except asyncio.TimeoutError:
            raise
        except asyncio.IncompleteReadError as exc:
            raise ConnectionError("SDRplay bridge closed the stream") from exc
        return int(count), int(flags), int(seq), payload

    # -- lifecycle -------------------------------------------------------
    async def open(self) -> None:
        if self._writer is not None:
            return
        try:
            self._reader, self._writer = await asyncio.wait_for(
                asyncio.open_connection(self.host, self.port), timeout=3.0
            )
            hello = await asyncio.wait_for(self._reader.readexactly(_HELLO.size), timeout=3.0)
            magic, version, rate, hw_ver, tuner, duo_mode, serial_raw = _HELLO.unpack(hello)
            if magic != _HELLO_MAGIC or version != 1:
                raise RuntimeError("not an SDRplay bridge server")
            serial = serial_raw.split(b"\0", 1)[0].decode("utf-8", "replace").strip()
            self._serial = serial
            self.info.name = f"SDRplay RSP {serial}".strip()
            self.info.tuner = "SDRplay RSP"
            self.info.driver = "sdrplay"
            self.info.max_sample_rate = SDRPLAY_BRIDGE_MAX_RATE
            self.info.min_freq = 10_000
            self.info.max_freq = 2_000_000_000
            self.info.sample_rate = self.sample_rate
            self.info.gain_db = round(self.gain / 10.0, 1) if self.gain is not None else None
            self._hw_ver = int(hw_ver)
            self._duo_mode = int(duo_mode)
            self._reset_stream_state()
            await self._bridge_cmd(_CMD_SET_RATE, self.sample_rate)
            if self.gain is not None:
                await self._bridge_cmd(_CMD_SET_GAIN_MODE, 1)
                await self._bridge_cmd(_CMD_SET_GAIN, self.gain)
            else:
                await self._bridge_cmd(_CMD_SET_GAIN_MODE, 0)
            if self._ppm:
                await self._bridge_cmd(_CMD_SET_PPM, int(round(self._ppm * 1000.0)))
            self.info.connected = True
            log.info(
                "connected to SDRplay bridge %s:%d: %s (hw=%d, %.2f MS/s)",
                self.host, self.port, self.info.name, self._hw_ver, self.sample_rate / 1e6,
            )
        except Exception:
            await self.close()
            raise

    async def close(self) -> None:
        writer, self._writer = self._writer, None
        self._reader = None
        self._freq = 0
        self._offset_hz = 0.0
        self._mix_phase = 0.0
        self._iq_tail = np.zeros(0, dtype=np.complex64)
        self._decim_tail = np.zeros(0, dtype=np.complex64)
        self._reset_spectrum_filters()
        self._reset_accumulator()
        if writer is not None:
            writer.close()
            try:
                await asyncio.wait_for(writer.wait_closed(), timeout=1.0)
            except Exception:  # noqa: BLE001
                pass
        self.info.connected = False

    # -- control ---------------------------------------------------------
    async def tune(self, freq: int, mode: str) -> None:
        changed_mode = mode != self._mode
        if changed_mode:
            self._deemph = 0.0
            self._mode = mode
        changed = freq != self._freq or not self._freq
        if not changed and self._offset_hz == 0.0:
            return
        self._freq = int(freq)
        self._offset_hz = 0.0
        self._mix_phase = 0.0
        self._iq_tail = np.zeros(0, dtype=np.complex64)
        self._decim_tail = np.zeros(0, dtype=np.complex64)
        if changed:
            self._reset_spectrum_filters()
            await self._bridge_cmd(_CMD_SET_FREQ, int(freq))

    async def set_gain(self, db: float | None) -> bool:
        if db is None:
            tenths = None
        else:
            try:
                value = float(db)
            except (TypeError, ValueError):
                return False
            if not math.isfinite(value):
                return False
            value = max(0.0, min(50.0, value))
            tenths = int(round(value * 10.0))
        self.gain = tenths
        self.info.gain_db = round(tenths / 10.0, 1) if tenths is not None else None
        if self._writer is None:
            return True
        if tenths is None:
            await self._bridge_cmd(_CMD_SET_GAIN_MODE, 0)
        else:
            await self._bridge_cmd(_CMD_SET_GAIN_MODE, 1)
            await self._bridge_cmd(_CMD_SET_GAIN, tenths)
        self._reset_spectrum_filters()
        return True

    async def set_sample_rate(self, hz: int) -> bool:
        try:
            hz = int(hz)
        except (TypeError, ValueError):
            return False
        if hz < SDRPLAY_BRIDGE_MIN_RATE or hz > SDRPLAY_BRIDGE_MAX_RATE:
            return False
        if hz == self.sample_rate and self.info.sample_rate == hz:
            return True
        if self._writer is None:
            self.sample_rate = hz
            self.info.sample_rate = hz
            self._set_block_rate(hz)
            return True
        await self._bridge_cmd(_CMD_SET_RATE, hz)
        self.sample_rate = hz
        self.info.sample_rate = hz
        self._set_block_rate(hz)
        self._reset_stream_state()
        self._filter_cache.clear()
        self._deemph = 0.0
        return True

    def _set_block_rate(self, hz: int) -> None:
        self._block_samples = self._calc_block_samples(hz)
        self._block = self._block_samples * 2
        self._iq_tail = np.zeros(0, dtype=np.complex64)
        self._decim_tail = np.zeros(0, dtype=np.complex64)

    # -- data path -------------------------------------------------------
    async def _take_iq_block(self) -> tuple[bytes, bytes]:
        block = self._block_samples
        limit = block * 12
        while self._acc_samples < block:
            count, flags, _seq, payload = await self._read_frame(timeout=1.0)
            if flags & _FRAME_FLAG_RESET:
                self._reset_accumulator()
            half = count * 2
            self._acc_i.extend(payload[:half])
            self._acc_q.extend(payload[half:])
            self._acc_samples += count
            if self._acc_samples > limit:
                drop = self._acc_samples - block * 4
                del self._acc_i[: drop * 2]
                del self._acc_q[: drop * 2]
                self._acc_samples -= drop
        ib = bytes(self._acc_i[: block * 2])
        qb = bytes(self._acc_q[: block * 2])
        del self._acc_i[: block * 2]
        del self._acc_q[: block * 2]
        self._acc_samples -= block
        return ib, qb

    async def read(self) -> AudioChunk:
        try:
            ib, qb = await self._take_iq_block()
        except asyncio.TimeoutError as exc:
            raise ConnectionError("SDRplay bridge stream timeout") from exc
        n = self._block_samples
        i = np.frombuffer(ib, dtype="<i2").astype(np.float32) / _SDRPLAY_BRIDGE_FULL_SCALE
        q = np.frombuffer(qb, dtype="<i2").astype(np.float32) / _SDRPLAY_BRIDGE_FULL_SCALE
        iq = (i + 1j * q).astype(np.complex64, copy=False)
        iu = np.clip(i * 127.5 + 127.5, 0.0, 255.0).astype(np.uint8)
        qu = np.clip(q * 127.5 + 127.5, 0.0, 255.0).astype(np.uint8)
        raw = np.empty(n * 2, dtype=np.uint8)
        raw[0::2] = iu
        raw[1::2] = qu
        chunk = self._demod_iq(iq)
        chunk.iq_cu8 = raw.tobytes()
        return chunk

    async def skip(self) -> None:
        try:
            await self._take_iq_block()
        except asyncio.TimeoutError as exc:
            raise ConnectionError("SDRplay bridge stream timeout") from exc

    async def drain(self, quiet: float = 0.02, budget: float = 0.08) -> int:
        discarded = 0
        self._reset_accumulator()
        deadline = time.monotonic() + max(0.0, float(budget))
        while True:
            remaining = deadline - time.monotonic()
            if remaining <= 0:
                break
            try:
                count, flags, _seq, _payload = await self._read_frame(
                    timeout=max(0.001, min(float(quiet), remaining))
                )
            except asyncio.TimeoutError:
                break
            except ConnectionError:
                raise
            if flags & _FRAME_FLAG_RESET:
                self._reset_accumulator()
            discarded += count
        if discarded:
            self._iq_tail = np.zeros(0, dtype=np.complex64)
            self._decim_tail = np.zeros(0, dtype=np.complex64)
            self._mix_phase = 0.0
        return discarded
