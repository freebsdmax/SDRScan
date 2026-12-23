# SPDX-License-Identifier: GPL-3.0-or-later
"""Unit tests for the UVD 740 MHz decoder (dump740-compatible protocol)."""
from __future__ import annotations

import asyncio
import sys
import time
import unittest
from pathlib import Path
from unittest import mock

import numpy as np

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "server" / "core"))

from app import uvd  # noqa: E402
from app.models import SdrInfo  # noqa: E402
from app.tuners import multi  # noqa: E402
from app.tuners.base import AudioChunk, SdrDevice  # noqa: E402


HIGH = (220, 220)
LOW = (127, 127)


def _cu8_buffer(n_samples: int, pulses: list[int], rate: int = 2_000_000) -> bytes:
    """Build cu8 IQ with magnitude spikes at the given 2 MS/s sample indices."""
    out = np.empty((n_samples * 2,), dtype=np.uint8)
    out[0::2] = LOW[0]
    out[1::2] = LOW[1]
    for index in pulses:
        out[index * 2 : index * 2 + 2] = HIGH
    return out.tobytes()


def _message_pulses(kind: int, data: int, start: int) -> list[int]:
    pulses = [start] + [start + off for off in uvd._TIMINGS[kind]]
    last_pulse = start + uvd._TIMINGS[kind][-1]
    for bit in range(20):
        if (data >> bit) & 1:
            # Both redundant copies of the 20-bit data field.
            pulses.append(last_pulse + 8 + bit * 16)
            pulses.append(last_pulse + 8 + bit * 16 + 320)
    return pulses


class UvdDecoderTests(unittest.TestCase):
    def test_decode_all_message_types(self) -> None:
        # ZK1 code field; ZK2 altitude 12340 m absolute / fuel 65 %;
        # ZK3 speed 880 km/h / angle 125 deg.
        zk1 = 0xABCDE
        zk2 = (0x1 << 16) | (1 << 14) | 0x1234  # fuel nibble 1 -> 5 %
        zk3 = 0x088 | (0x125 << 10)  # speed BCD 088 -> 880 km/h, angle 125 deg
        pulses: list[int] = []
        pulses += _message_pulses(uvd.TYPE_ZK1, zk1, 50)
        pulses += _message_pulses(uvd.TYPE_ZK2, zk2, 950)
        pulses += _message_pulses(uvd.TYPE_ZK3, zk3, 1900)
        raw = _cu8_buffer(3200, pulses)

        decoder = uvd.UvdDecoder()
        messages = decoder.feed(raw, 2_000_000)
        self.assertEqual([m["type"] for m in messages], ["ZK1", "ZK2", "ZK3"])
        self.assertEqual(messages[0]["code"], "abcde")
        self.assertEqual(messages[0]["raw"], f"*{(1 << 24) | zk1:08x};")
        self.assertEqual(messages[1]["altitude_m"], 12340)
        self.assertEqual(messages[1]["altitude_type"], "absolute")
        self.assertEqual(messages[1]["fuel_percent"], 5)
        self.assertEqual(messages[2]["speed_kmh"], 880)
        self.assertEqual(messages[2]["angle_deg"], 125)
        snap = decoder.snapshot()
        self.assertEqual(snap["messages_total"], 3)
        self.assertEqual([m["type"] for m in snap["messages"]], ["ZK3", "ZK2", "ZK1"])

    def test_decodes_message_split_across_feeds(self) -> None:
        zk3 = 0x045 | (0x310 << 10)
        start = 300
        pulses = _message_pulses(uvd.TYPE_ZK3, zk3, start)
        raw = _cu8_buffer(1400, pulses)
        decoder = uvd.UvdDecoder()
        # Split inside the last header pulse/data region so the message spans
        # both feeds and must be decoded exactly once from the overlap tail.
        first = raw[: (start + 40) * 2]
        second = raw[(start + 40) * 2 :]
        messages = decoder.feed(first, 2_000_000) + decoder.feed(second, 2_000_000)
        self.assertEqual(len(messages), 1)
        self.assertEqual(messages[0]["speed_kmh"], 450)
        self.assertEqual(messages[0]["angle_deg"], 310)

    def test_accepts_fobos_8msps_cu8_by_decimating(self) -> None:
        zk2 = (0x6 << 16) | 0x0456  # fuel nibble 6 -> 30 %, relative altitude 4560 m
        pulses = _message_pulses(uvd.TYPE_ZK2, zk2, 100)
        base = _cu8_buffer(1400, pulses)
        arr = np.frombuffer(base, dtype=np.uint8).reshape(-1, 2)
        # 8 MS/s -> 2 MS/s by repeating each complex sample four times.
        wide = np.repeat(arr, 4, axis=0).tobytes()
        decoder = uvd.UvdDecoder()
        messages = decoder.feed(wide, 8_000_000)
        self.assertEqual(len(messages), 1)
        self.assertEqual(messages[0]["altitude_m"], 4560)
        self.assertEqual(messages[0]["altitude_type"], "relative")
        self.assertEqual(messages[0]["fuel_percent"], 30)

    def test_bcd_and_fuel_mapping(self) -> None:
        self.assertEqual(uvd.bcd_decode(0x125, 3), 125)
        self.assertEqual(uvd.bcd_decode(0x1234, 4), 1234)
        for nibble, expected in ((0, 0), (10, 50), (11, 60), (15, 100)):
            fields, _ = uvd._decode_fields(uvd.TYPE_ZK2, nibble << 16)
            self.assertEqual(fields["fuel_percent"], expected)


class _FakeSdr(SdrDevice):
    def __init__(self, dev_id: str, raw_chunks: list[bytes] | None = None) -> None:
        self.info = SdrInfo(
            id=dev_id, name=dev_id, driver="fake", min_freq=50_000_000,
            max_freq=6_000_000_000, sample_rate=2_400_000, max_sample_rate=10_000_000,
        )
        self.sample_rate = 2_400_000
        self.chunks = list(raw_chunks or [])
        self.tuned: list[tuple[int, str]] = []
        self.rates: list[int] = []
        self.iq_enabled = False
        self.closed = False

    async def open(self) -> None:
        self.info.connected = True

    async def close(self) -> None:
        self.closed = True

    async def tune(self, freq: int, mode: str) -> None:
        self.tuned.append((int(freq), str(mode)))

    async def read(self) -> AudioChunk:
        await asyncio.sleep(0.005)
        raw = self.chunks.pop(0) if self.chunks else b""
        return AudioChunk(pcm=b"", rssi=-50.0, ts=time.time(), iq_cu8=raw)

    async def skip(self) -> None:
        await asyncio.sleep(0.005)

    def set_offset(self, hz: float) -> bool:
        return True

    def set_sample_rate(self, hz: int) -> bool:
        self.sample_rate = int(hz)
        self.info.sample_rate = int(hz)
        self.rates.append(int(hz))
        return True

    def set_compute_mode(self, mode: str) -> None:
        pass

    def set_iq_recording_enabled(self, enabled: bool) -> None:
        self.iq_enabled = bool(enabled)

    async def drain(self, quiet: float = 0.02, budget: float = 0.08) -> int:
        return 0


class UvdMultiDeviceTests(unittest.IsolatedAsyncioTestCase):
    async def test_role_selection_enables_decoder_and_removal_stops_it(self) -> None:
        zk3 = 0x088 | (0x125 << 10)
        raw = _cu8_buffer(4000, _message_pulses(uvd.TYPE_ZK3, zk3, 50))
        first = _FakeSdr("rx-a")
        second = _FakeSdr("rx-b", [raw])
        with mock.patch.object(multi.config, "receiver_settings",
                               return_value={"sample_rate": 2_400_000}), \
                mock.patch.object(multi.config, "save_receiver_settings"):
            device = multi.MultiDevice([first, second])
            await device.open()
            try:
                snap = device.uvd_snapshot()
                self.assertFalse(snap["selected"])
                self.assertFalse(snap["running"])
                self.assertEqual(snap["messages_total"], 0)

                self.assertTrue(await device.set_device_config("rx-b", role="uvd"))
                for _ in range(30):
                    await asyncio.sleep(0.01)
                    if device.uvd_snapshot()["messages_total"]:
                        break
                snap = device.uvd_snapshot()
                self.assertTrue(snap["selected"])
                self.assertTrue(snap["running"])
                self.assertEqual(snap["scanner_id"], "rx-b")
                self.assertEqual(snap["messages_total"], 1)
                self.assertEqual(snap["messages"][0]["type"], "ZK3")
                self.assertEqual(snap["messages"][0]["speed_kmh"], 880)
                self.assertEqual(second.sample_rate, 2_000_000)
                self.assertEqual(second.tuned[-1][0], 740_000_000)
                self.assertTrue(second.iq_enabled)

                self.assertTrue(await device.set_device_config("rx-b", role="both"))
                snap = device.uvd_snapshot()
                self.assertFalse(snap["selected"])
                self.assertFalse(snap["running"])
                self.assertEqual(snap["messages_total"], 0)
                self.assertEqual(second.sample_rate, 2_400_000)
                self.assertFalse(second.iq_enabled)

                # Selecting another scanner releases the previous UVD role.
                self.assertTrue(await device.set_device_config("rx-a", role="uvd"))
                self.assertEqual(device.uvd_snapshot()["scanner_id"], "rx-a")
                roles = {slot.device.info.id: slot.role for slot in device.slots}
                self.assertEqual(roles, {"rx-a": "uvd", "rx-b": "both"})
            finally:
                await device.close()


if __name__ == "__main__":
    unittest.main()
