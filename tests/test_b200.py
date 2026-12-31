# SPDX-License-Identifier: GPL-3.0-or-later
"""B200mini tuner tests against an in-process fake UHD module (no hardware)."""
from __future__ import annotations

import asyncio
import ctypes
import math
import os
import sys
import time
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "server" / "core"))

from app.tuners import b200  # noqa: E402
from app.tuners.b200 import B200Device, list_b200_devices  # noqa: E402


class FakeUhdLib:
    """Python implementation of the sdrscan-uhd C ABI used by b200.py."""

    def __init__(self) -> None:
        self.next_handle = 1
        self.handles: dict[int, dict] = {}
        self.abandoned: list[int] = []
        self.closed: list[int] = []
        self.files: dict[int, float] = {}
        self.fatal_after: int | None = None
        self.recv_count = 0

    def list(self) -> str:
        if os.environ.get("FAKE_UHD_NO_DEVICES") == "1":
            return ""
        return "FAKE123456\tB200mini\tB200mini\n"

    def open(
        self, serial: str, args: str, rate: float, freq: float, gain: float,
        antenna: str, bandwidth: float,
    ) -> tuple[int | None, str]:
        if serial == "NOPE":
            return None, "No devices found"
        handle = self.next_handle
        self.next_handle += 1
        self.handles[handle] = {
            "serial": serial or "FAKE123456",
            "product": "B200mini",
            "rate": float(rate),
            "freq": float(freq),
            "gain": float(gain),
            "antenna": antenna or "RX2",
            "bandwidth": float(bandwidth),
            "args": args,
        }
        self.files[handle] = 0.0
        return handle, ""

    def control(self, handle: int, line: str) -> tuple[int, str]:
        state = self.handles.get(handle)
        if state is None:
            return -1, "USRP device disconnected"
        cmd, _, arg = str(line).strip().partition(" ")
        cmd = cmd.upper()
        arg = arg.strip()
        if cmd == "PING":
            return 0, "pong"
        if cmd == "HELLO":
            return 0, (
                f"connected rate={state['rate']:.3f} freq={state['freq']:.3f} "
                f"gain={state['gain']:.3f} bandwidth={state['bandwidth']:.3f} "
                f"antenna={state['antenna']} otw=sc12 clock=internal time=internal "
                f"serial={state['serial']} product={state['product']}"
            )
        if cmd == "STATE":
            return 0, (
                f"rate={state['rate']:.3f} freq={state['freq']:.3f} "
                f"gain={state['gain']:.3f} bandwidth={state['bandwidth']:.3f} "
                f"antenna={state['antenna']}"
            )
        if cmd == "TUNE":
            state["freq"] = float(arg)
            return 0, f"{state['freq']:.3f}"
        if cmd == "RATE":
            state["rate"] = float(arg)
            return 0, f"{state['rate']:.3f}"
        if cmd == "GAIN":
            state["gain"] = float(arg)
            return 0, f"{state['gain']:.3f}"
        if cmd == "ANTENNA":
            if arg not in ("TX/RX", "RX2"):
                return -1, "invalid antenna"
            state["antenna"] = arg
            return 0, arg
        if cmd == "BANDWIDTH":
            if arg.lower() in ("", "auto", "0"):
                state["bandwidth"] = state["rate"]
            else:
                state["bandwidth"] = float(arg)
            return 0, f"{state['bandwidth']:.3f}"
        return -1, f"unknown command {cmd}"

    def recv(
        self, handle: int, buf, max_samples: int, timeout_ms: int,
    ) -> tuple[int, int]:
        del timeout_ms
        if handle not in self.handles:
            return -1, 2
        self.recv_count += 1
        if self.fatal_after is not None and self.recv_count >= self.fatal_after:
            return -1, 2
        time.sleep(0.005)
        rate = max(1.0, float(self.handles[handle]["rate"]))
        phase0 = self.files.get(handle, 0.0)
        step = 2.0 * math.pi * 25_000.0 / rate
        n = int(max_samples)
        out = bytearray(n * 4)
        for i in range(n):
            ph = phase0 + step * i
            re = int(round(12000.0 * math.cos(ph)))
            im = int(round(12000.0 * math.sin(ph)))
            off = i * 4
            out[off:off + 2] = int(re).to_bytes(2, "little", signed=True)
            out[off + 2:off + 4] = int(im).to_bytes(2, "little", signed=True)
        self.files[handle] = phase0 + step * n
        ctypes.memmove(ctypes.addressof(buf), bytes(out), len(out))
        flags = 1 if os.environ.get("FAKE_UHD_OVERFLOW") == "1" else 0
        return n, flags

    def abandon(self, handle: int) -> None:
        self.abandoned.append(handle)

    def close(self, handle: int) -> None:
        self.closed.append(handle)
        self.handles.pop(handle, None)


class B200NativeModuleTests(unittest.IsolatedAsyncioTestCase):
    def setUp(self) -> None:
        self._old_test_lib = b200._UHD_TEST_LIB
        self.fake = FakeUhdLib()
        b200._UHD_TEST_LIB = self.fake

    def tearDown(self) -> None:
        b200._UHD_TEST_LIB = self._old_test_lib

    async def test_list_and_open_stream_and_controls(self) -> None:
        items = list_b200_devices()
        self.assertEqual(len(items), 1)
        self.assertEqual(items[0]["serial"], "FAKE123456")
        self.assertEqual(items[0]["product"], "B200mini")

        dev = B200Device(
            dev_id="b200-FAKE123456",
            serial="FAKE123456",
            sample_rate=2_000_000,
            gain=30.0,
        )
        try:
            await dev.open()
            self.assertTrue(dev.info.connected)
            self.assertEqual(dev.info.driver, "b200")
            self.assertEqual(dev.sample_rate, 2_000_000)
            self.assertIn("B200mini", dev.info.name)
            self.assertEqual(dev.info.gain_db, 30.0)

            await dev.tune(145_500_000, "nfm")
            self.assertEqual(dev._freq, 145_500_000)
            dev.set_iq_recording_enabled(True)
            chunk = await asyncio.wait_for(dev.read(), timeout=5.0)
            self.assertTrue(chunk.pcm)
            self.assertIsNotNone(chunk.spectrum)
            self.assertIsNotNone(chunk.iq_cu8)
            self.assertEqual(len(chunk.iq_cu8) % 2, 0)

            self.assertTrue(await dev.set_gain(45.5))
            self.assertAlmostEqual(dev.info.gain_db, 45.5, places=1)
            self.assertTrue(await dev.set_sample_rate(4_000_000))
            self.assertEqual(dev.sample_rate, 4_000_000)
            self.assertEqual(dev.info.sample_rate, 4_000_000)
            self.assertTrue(await dev.set_hardware_option("antenna", "TX/RX"))
            self.assertEqual(dev._antenna, "TX/RX")
            self.assertFalse(await dev.set_hardware_option("antenna", "bad"))
            self.assertFalse(await dev.set_sample_rate(100))
            self.assertFalse(await dev.set_sample_rate(100_000_000))

            dev.set_wideband_iq_enabled(True)
            chunk2 = await asyncio.wait_for(dev.read(), timeout=5.0)
            self.assertIsNotNone(chunk2.raw_iq)
            self.assertEqual(chunk2.raw_iq_scale, 1.0)
        finally:
            await dev.close()
        self.assertFalse(dev.info.connected)
        self.assertEqual(len(self.fake.closed), 1)

    async def test_overflow_flag_does_not_break_stream(self) -> None:
        old = os.environ.get("FAKE_UHD_OVERFLOW")
        os.environ["FAKE_UHD_OVERFLOW"] = "1"
        dev = B200Device(
            dev_id="b200-overflow",
            serial="FAKE123456",
            sample_rate=2_000_000,
            gain=20.0,
        )
        try:
            await dev.open()
            for _ in range(3):
                chunk = await asyncio.wait_for(dev.read(), timeout=5.0)
                self.assertTrue(chunk.pcm)
            self.assertGreaterEqual(dev._overflow_count, 1)
        finally:
            await dev.close()
            if old is None:
                os.environ.pop("FAKE_UHD_OVERFLOW", None)
            else:
                os.environ["FAKE_UHD_OVERFLOW"] = old

    async def test_missing_library_is_graceful(self) -> None:
        b200._UHD_TEST_LIB = False
        self.assertEqual(list_b200_devices(), [])
        dev = B200Device(serial="FAKE123456")
        with self.assertRaises(RuntimeError):
            await dev.open()
        self.assertFalse(dev.info.connected)

    async def test_open_failure_is_clear(self) -> None:
        dev = B200Device(serial="NOPE")
        with self.assertRaises(RuntimeError) as ctx:
            await dev.open()
        self.assertIn("UHD open failed", str(ctx.exception))
        self.assertFalse(dev.info.connected)

    async def test_stream_failure_abandons_session(self) -> None:
        self.fake.fatal_after = 1
        dev = B200Device(
            dev_id="b200-fault",
            serial="FAKE123456",
            sample_rate=2_000_000,
        )
        await dev.open()
        with self.assertRaises(ConnectionError):
            await asyncio.wait_for(dev.read(), timeout=5.0)
        await dev.close()
        self.assertEqual(len(self.fake.abandoned), 1)
        self.assertEqual(len(self.fake.closed), 1)


class B200ConfigTests(unittest.TestCase):
    def test_config_defaults_exist(self) -> None:
        from app import config

        self.assertEqual(config.B200_SAMPLE_RATE, 8_000_000)
        self.assertIn("b200_serial", config.DEFAULTS)
        self.assertIn("b200_sample_rate", config.DEFAULTS)
        self.assertIn("b200_antenna", config.DEFAULTS)
        self.assertIn("b200_args", config.DEFAULTS)


if __name__ == "__main__":
    unittest.main()
