# SPDX-License-Identifier: GPL-3.0-or-later
"""Android USRP B200/B200mini receiver backed by the glibc UHD helper.

The helper process (``libsdrscan_uhd_bridge_glibc.so`` launched through the
bundled glibc loader) owns the USB device and UHD session, listens on a
control port and a data port, and streams interleaved sc16 IQ frames.  This
module mirrors the desktop ``B200Device`` DSP/DSP-control surface while using
the local bridge protocol instead of loading libuhd in-process.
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
from .sdrplay_bridge import SdrplayBridgeDevice

log = logging.getLogger(__name__)

B200_BRIDGE_MIN_RATE = 1_000_000
B200_BRIDGE_MAX_RATE = 56_000_000
_B200_FULL_SCALE = 32768.0
_FRAME = struct.Struct("<4sIII")
_FRAME_MAGIC = b"UHDB"
_FRAME_FLAG_OVERFLOW = 1
_FRAME_FLAG_FATAL = 2

_B200_ANTENNAS = ("TX/RX", "RX2")
_B200_FILTER_CHOICES = (
    200_000, 500_000, 1_000_000, 2_000_000, 4_000_000, 8_000_000, 10_000_000,
    16_000_000, 20_000_000, 25_000_000, 32_000_000, 40_000_000, 50_000_000,
    56_000_000,
)


def _parse_kv(line: str) -> dict[str, str]:
    out: dict[str, str] = {}
    for token in str(line or "").split():
        if "=" in token:
            key, value = token.split("=", 1)
            out[key.strip().lower()] = value.strip()
    return out


class B200BridgeDevice(SdrplayBridgeDevice):
    """USRP B200mini exposed by the Android glibc UHD bridge."""

    def __init__(
        self,
        host: str,
        port: int,
        dev_id: str = "b2000",
        sample_rate: int = 8_000_000,
        gain: float | None = None,
        antenna: str = "",
        args: str = "",
    ) -> None:
        rate = int(max(B200_BRIDGE_MIN_RATE, min(B200_BRIDGE_MAX_RATE, int(sample_rate or 8_000_000))))
        # Reuse the bridge/RTL DSP scaffold; override the SDRplay metadata below.
        super().__init__(host, port, dev_id=dev_id, sample_rate=rate, gain=None)
        self.sample_rate = rate
        self.host = host
        self.port = int(port)
        self.ctrl_port = int(port)
        self.data_port = int(port) + 1
        self._data_reader: asyncio.StreamReader | None = None
        self._data_writer: asyncio.StreamWriter | None = None
        self._ctrl_lock = asyncio.Lock()
        self._ctrl_buf = bytearray()
        self._serial = ""
        self._product = "B200mini"
        self._otw = "sc16"
        self._antenna = antenna or "RX2"
        self._args = str(args or "").strip()
        self._bandwidth_hz: int | None = None
        self._gain_db = 40.0 if gain is None else max(0.0, min(76.0, float(gain)))
        self.gain = int(round(self._gain_db * 10.0))
        self.info = SdrInfo(
            id=dev_id,
            name="USRP B200mini",
            driver="b200",
            min_freq=70_000_000,
            max_freq=6_000_000_000,
            sample_rate=rate,
            tuner="B200mini",
            max_sample_rate=B200_BRIDGE_MAX_RATE,
            gain_db=round(self._gain_db, 1),
        )
        self.info.connected = False
        self.max_sample_rate = B200_BRIDGE_MAX_RATE
        self.min_sample_rate = B200_BRIDGE_MIN_RATE
        self._block_samples = self._calc_block_samples(rate)
        self._block = self._block_samples * 4
        self._acc = bytearray()
        self._acc_samples = 0
        self._wideband_iq = False
        self.want_iq_cu8 = True

    def set_wideband_iq_enabled(self, enabled: bool) -> None:
        self._wideband_iq = bool(enabled)

    def set_iq_recording_enabled(self, enabled: bool) -> None:
        self.want_iq_cu8 = bool(enabled)

    @staticmethod
    def _calc_block_samples(rate: int) -> int:
        return max(16_384, int(round(rate * 0.016)))

    def _set_block_rate(self, hz: int) -> None:
        self._block_samples = self._calc_block_samples(hz)
        self._block = self._block_samples * 4
        self._iq_tail = np.zeros(0, dtype=np.complex64)
        self._decim_tail = np.zeros(0, dtype=np.complex64)
        self._acc.clear()
        self._acc_samples = 0

    def _reset_bridge_stream(self) -> None:
        self._acc.clear()
        self._acc_samples = 0
        self._iq_tail = np.zeros(0, dtype=np.complex64)
        self._decim_tail = np.zeros(0, dtype=np.complex64)
        self._mix_phase = 0.0
        self._reset_spectrum_filters()

    # -- control channel -------------------------------------------------

    async def _ctrl_read_line(self, timeout: float = 5.0) -> str:
        reader = self._reader
        if reader is None:
            raise ConnectionError("B200 bridge is not connected")
        while True:
            pos = self._ctrl_buf.find(b"\n")
            if pos >= 0:
                raw = bytes(self._ctrl_buf[:pos])
                del self._ctrl_buf[: pos + 1]
                return raw.decode("utf-8", "replace").strip()
            chunk = await asyncio.wait_for(reader.read(1024), timeout=timeout)
            if not chunk:
                raise ConnectionError("B200 bridge control channel closed")
            self._ctrl_buf.extend(chunk)

    async def _ctrl_cmd(self, line: str, timeout: float = 5.0) -> str:
        writer = self._writer
        if writer is None:
            raise ConnectionError("B200 bridge is not connected")
        async with self._ctrl_lock:
            writer.write((line.rstrip("\r\n") + "\n").encode("utf-8"))
            await asyncio.wait_for(writer.drain(), timeout=timeout)
            reply = await self._ctrl_read_line(timeout=timeout)
        if reply.startswith("OK"):
            return reply[2:].strip()
        if reply.startswith("ERR"):
            raise RuntimeError(reply[3:].strip() or "B200 bridge command failed")
        return reply

    # -- lifecycle -------------------------------------------------------

    async def open(self) -> None:
        if self._writer is not None:
            return
        try:
            self._reader, self._writer = await asyncio.wait_for(
                asyncio.open_connection(self.host, self.ctrl_port), timeout=5.0
            )
            self._data_reader, self._data_writer = await asyncio.wait_for(
                asyncio.open_connection(self.host, self.data_port), timeout=5.0
            )
            hello = await self._ctrl_read_line(timeout=8.0)
            if not hello.startswith("OK"):
                raise RuntimeError(hello or "B200 bridge did not send hello")
            kv = _parse_kv(hello)
            self._serial = kv.get("serial", "")
            self._product = kv.get("product", "B200mini") or "B200mini"
            self._otw = kv.get("otw", "sc16") or "sc16"
            self._antenna = kv.get("antenna", self._antenna).replace("_", " ")
            self.info.name = (
                self._product if self._product.upper().startswith("USRP")
                else f"USRP {self._product}"
            )
            self.info.tuner = self._product
            self.info.driver = "b200"
            self.info.sample_rate = self.sample_rate
            self.info.gain_db = round(self._gain_db, 1)
            self._reset_bridge_stream()
            await self._apply_rate(self.sample_rate)
            try:
                reply = await self._ctrl_cmd(f"GAIN {self._gain_db:.1f}", timeout=4.0)
                actual_gain = float(reply.split()[0])
                if math.isfinite(actual_gain):
                    self._gain_db = actual_gain
                    self.gain = int(round(actual_gain * 10.0))
                    self.info.gain_db = round(actual_gain, 1)
            except (ValueError, IndexError):
                pass
            if self._antenna:
                with contextlib.suppress(Exception):
                    await self._ctrl_cmd(f"ANTENNA {self._antenna}", timeout=4.0)
            if self._bandwidth_hz:
                with contextlib.suppress(Exception):
                    await self._ctrl_cmd(f"BANDWIDTH {int(self._bandwidth_hz)}", timeout=4.0)
            self.info.connected = True
            log.info(
                "connected to B200 bridge %s:%d: %s serial=%s (%.2f MS/s, otw=%s)",
                self.host, self.ctrl_port, self.info.name, self._serial,
                self.sample_rate / 1e6, self._otw,
            )
        except Exception:
            await self.close()
            raise

    async def close(self) -> None:
        ctrl_writer, self._writer = self._writer, None
        data_writer, self._data_writer = self._data_writer, None
        reader, self._reader = self._reader, None
        self._data_reader = None
        self._ctrl_buf.clear()
        self._acc.clear()
        self._acc_samples = 0
        self._freq = 0
        self._offset_hz = 0.0
        self._mix_phase = 0.0
        self._iq_tail = np.zeros(0, dtype=np.complex64)
        self._decim_tail = np.zeros(0, dtype=np.complex64)
        self._reset_spectrum_filters()
        if ctrl_writer is not None:
            with contextlib.suppress(Exception):
                ctrl_writer.write(b"QUIT\n")
                await asyncio.wait_for(ctrl_writer.drain(), timeout=0.5)
            ctrl_writer.close()
            with contextlib.suppress(Exception):
                await asyncio.wait_for(ctrl_writer.wait_closed(), timeout=1.0)
        if data_writer is not None:
            data_writer.close()
            with contextlib.suppress(Exception):
                await asyncio.wait_for(data_writer.wait_closed(), timeout=1.0)
        del reader
        self.info.connected = False

    async def _apply_rate(self, hz: int) -> None:
        reply = await self._ctrl_cmd(f"RATE {int(hz)}", timeout=5.0)
        parts = reply.split()
        try:
            actual = int(round(float(parts[0])))
        except (ValueError, IndexError):
            actual = int(hz)
        self.sample_rate = actual
        self.info.sample_rate = actual
        self._set_block_rate(actual)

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
        if not changed:
            return
        self._reset_spectrum_filters()
        if self._writer is None:
            return
        reply = await self._ctrl_cmd(f"TUNE {int(freq)}", timeout=4.0)
        try:
            actual = int(round(float(reply.split()[0])))
        except (ValueError, IndexError):
            actual = int(freq)
        if actual > 0:
            self._freq = actual

    async def set_gain(self, db: float | None) -> bool:
        if db is None:
            return False
        try:
            value = float(db)
        except (TypeError, ValueError):
            return False
        if not math.isfinite(value):
            return False
        value = max(0.0, min(76.0, value))
        self._gain_db = value
        self.gain = int(round(value * 10.0))
        self.info.gain_db = round(value, 1)
        if self._writer is not None:
            try:
                reply = await self._ctrl_cmd(f"GAIN {value:.1f}", timeout=4.0)
                actual = float(reply.split()[0])
                if math.isfinite(actual):
                    self._gain_db = actual
                    self.gain = int(round(actual * 10.0))
                    self.info.gain_db = round(actual, 1)
            except Exception:  # noqa: BLE001
                return False
        self._reset_spectrum_filters()
        return True

    async def set_sample_rate(self, hz: int) -> bool:
        try:
            hz = int(hz)
        except (TypeError, ValueError):
            return False
        if hz < B200_BRIDGE_MIN_RATE or hz > B200_BRIDGE_MAX_RATE:
            return False
        if hz == self.sample_rate and self.info.sample_rate == hz:
            return True
        if self._writer is None:
            self.sample_rate = hz
            self.info.sample_rate = hz
            self._set_block_rate(hz)
            return True
        try:
            await self._apply_rate(hz)
        except Exception:  # noqa: BLE001
            return False
        self._reset_bridge_stream()
        self._filter_cache.clear()
        self._deemph = 0.0
        return True

    def set_bandwidth(self, hz: int | None) -> None:
        if hz is None:
            self._bandwidth_hz = None
        else:
            try:
                value = int(hz)
            except (TypeError, ValueError):
                return
            if 100_000 <= value <= 64_000_000:
                self._bandwidth_hz = value
        if self._writer is not None:
            with contextlib.suppress(Exception):
                asyncio.get_running_loop().create_task(self._apply_bandwidth())

    async def _apply_bandwidth(self) -> None:
        if self._writer is None:
            return
        arg = "auto" if not self._bandwidth_hz else str(int(self._bandwidth_hz))
        with contextlib.suppress(Exception):
            await self._ctrl_cmd(f"BANDWIDTH {arg}", timeout=4.0)

    def hardware_options(self) -> dict:
        return {
            "driver": "b200",
            "serial": self._serial,
            "antenna": self._antenna,
            "antenna_supported": True,
            "antenna_options": list(_B200_ANTENNAS),
            "baseband_filter_hz": self._bandwidth_hz,
            "baseband_filter_supported": True,
            "baseband_filter_choices": list(_B200_FILTER_CHOICES),
            "wire_format": self._otw,
            # The Android helper's UHD session is created when the USB receiver
            # is attached; USB/stream options can only be changed by restarting it.
            "wire_format_supported": False,
            "wire_format_options": ["sc16", "sc12", "sc8"],
            "num_recv_frames_supported": False,
            "recv_frame_size_supported": False,
            "master_clock_rate_supported": False,
            "clock_source_supported": False,
            "time_source_supported": False,
            "max_sample_rate": B200_BRIDGE_MAX_RATE,
        }

    async def set_hardware_option(self, key: str, value: object) -> bool:
        name = str(key or "").strip().lower()
        if name in ("antenna", "rx_antenna"):
            antenna = str(value or "").strip()
            if antenna not in _B200_ANTENNAS:
                return False
            self._antenna = antenna
            if self._writer is not None:
                try:
                    reply = await self._ctrl_cmd(f"ANTENNA {antenna}", timeout=4.0)
                    self._antenna = reply.strip() or antenna
                except Exception:  # noqa: BLE001
                    return False
            return True
        if name in ("baseband_filter_hz", "bandwidth_hz"):
            if (
                value is None
                or (isinstance(value, str) and value.strip().lower() in ("", "auto", "0"))
                or (isinstance(value, (int, float)) and not isinstance(value, bool) and value == 0)
            ):
                self._bandwidth_hz = None
            else:
                try:
                    hz = int(round(float(value)))
                except (TypeError, ValueError):
                    return False
                if not (100_000 <= hz <= 64_000_000):
                    return False
                self._bandwidth_hz = hz
            if self._writer is not None:
                try:
                    await self._apply_bandwidth()
                except Exception:  # noqa: BLE001
                    return False
            return True
        return False

    # -- data path -------------------------------------------------------

    async def _read_frame(self, timeout: float) -> tuple[int, int, int, bytes]:
        reader = self._data_reader
        if reader is None:
            raise ConnectionError("B200 bridge data channel is not connected")
        try:
            header = await asyncio.wait_for(reader.readexactly(_FRAME.size), timeout=timeout)
            magic, count, flags, seq = _FRAME.unpack(header)
            if magic != _FRAME_MAGIC:
                raise ConnectionError("B200 bridge framing error")
            if count > 1_048_576:
                raise ConnectionError("B200 bridge invalid frame size")
            payload = b""
            if count:
                payload = await asyncio.wait_for(reader.readexactly(int(count) * 4), timeout=timeout)
            return int(count), int(flags), int(seq), payload
        except asyncio.TimeoutError:
            raise
        except asyncio.IncompleteReadError as exc:
            raise ConnectionError("B200 bridge closed the data stream") from exc

    async def _take_iq_bytes(self) -> bytes:
        block = self._block_samples
        limit = block * 8
        while self._acc_samples < block:
            count, flags, _seq, payload = await self._read_frame(timeout=1.5)
            if flags & _FRAME_FLAG_FATAL:
                raise ConnectionError("B200 USB stream lost")
            if flags & _FRAME_FLAG_OVERFLOW:
                self._reset_bridge_stream()
            self._acc.extend(payload)
            self._acc_samples += count
            if self._acc_samples > limit:
                drop = self._acc_samples - block * 4
                del self._acc[: drop * 4]
                self._acc_samples -= drop
        out = bytes(self._acc[: block * 4])
        del self._acc[: block * 4]
        self._acc_samples -= block
        return out

    async def read(self) -> AudioChunk:
        try:
            raw = await self._take_iq_bytes()
        except asyncio.TimeoutError as exc:
            raise ConnectionError("B200 bridge stream timeout") from exc

        def _process() -> AudioChunk:
            inter = np.frombuffer(raw, dtype="<i2").astype(np.float32) / _B200_FULL_SCALE
            i = inter[0::2]
            q = inter[1::2]
            iq = (i + 1j * q).astype(np.complex64, copy=False)
            if iq.size:
                iq -= iq.mean()
            chunk = self._demod_iq(iq)
            if self._wideband_iq:
                chunk.raw_iq = iq
                chunk.raw_iq_scale = 1.0
            if self.want_iq_cu8 or not self._wideband_iq:
                # Raw cu8 tap for IQ recording/UVD; derived from the same
                # DC-free IQ the live panorama/demodulator uses.
                flat = iq.reshape(-1).view(np.float32)
                cu8 = np.rint(
                    np.clip(flat * np.float32(127.5) + np.float32(127.5), 0.0, 255.0)
                ).astype(np.uint8)
                chunk.iq_cu8 = cu8.tobytes()
            return chunk

        return _process()

    async def skip(self) -> None:
        try:
            await self._take_iq_bytes()
        except asyncio.TimeoutError as exc:
            raise ConnectionError("B200 bridge stream timeout") from exc

    async def drain(self, quiet: float = 0.02, budget: float = 0.08) -> int:
        discarded = 0
        self._acc.clear()
        self._acc_samples = 0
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
            if flags & _FRAME_FLAG_FATAL:
                raise ConnectionError("B200 USB stream lost")
            discarded += count
        if discarded:
            self._acc.clear()
            self._acc_samples = 0
            self._iq_tail = np.zeros(0, dtype=np.complex64)
            self._decim_tail = np.zeros(0, dtype=np.complex64)
            self._mix_phase = 0.0
        return discarded
