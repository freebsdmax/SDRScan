# SPDX-License-Identifier: GPL-3.0-or-later
"""B200mini tuner tests against the fake UHD bridge (no hardware/UHD needed)."""
from __future__ import annotations

import asyncio
import os
import sys
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "server" / "core"))

from app.tuners import b200  # noqa: E402
from app.tuners.b200 import B200Device, list_b200_devices  # noqa: E402

FAKE = [sys.executable, str(Path(__file__).resolve().parent / "fake_uhd_bridge.py")]


class B200BridgeTests(unittest.IsolatedAsyncioTestCase):
    async def test_list_and_open_stream_and_controls(self) -> None:
        items = list_b200_devices(bridge_cmd=FAKE)
        self.assertEqual(len(items), 1)
        self.assertEqual(items[0]["serial"], "FAKE123456")
        self.assertEqual(items[0]["product"], "B200mini")

        dev = B200Device(
            dev_id="b200-FAKE123456",
            serial="FAKE123456",
            sample_rate=2_000_000,
            gain=30.0,
            bridge_cmd=FAKE,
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

    async def test_overflow_flag_does_not_break_stream(self) -> None:
        old = os.environ.get("FAKE_UHD_OVERFLOW")
        os.environ["FAKE_UHD_OVERFLOW"] = "1"
        dev = B200Device(
            dev_id="b200-overflow",
            serial="FAKE123456",
            sample_rate=2_000_000,
            gain=20.0,
            bridge_cmd=FAKE,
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

    async def test_missing_bridge_is_graceful(self) -> None:
        old = os.environ.get("SDRSCAN_UHD_BRIDGE")
        os.environ["SDRSCAN_UHD_BRIDGE"] = str(ROOT / "tests" / "does-not-exist-bridge")
        try:
            self.assertEqual(list_b200_devices(), [])
        finally:
            if old is None:
                os.environ.pop("SDRSCAN_UHD_BRIDGE", None)
            else:
                os.environ["SDRSCAN_UHD_BRIDGE"] = old

    async def test_open_failure_is_clear(self) -> None:
        dev = B200Device(
            serial="NOPE",
            bridge_cmd=[sys.executable, str(ROOT / "tests" / "does-not-exist-bridge.py")],
        )
        with self.assertRaises(RuntimeError):
            await dev.open()
        self.assertFalse(dev.info.connected)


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
