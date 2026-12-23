# SPDX-License-Identifier: GPL-3.0-or-later
"""Panorama slice map tests: clients label which receiver owns each range."""
from __future__ import annotations

import sys
import unittest
from pathlib import Path
from unittest import mock

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "server" / "core"))

from app.models import SdrInfo  # noqa: E402
from app.tuners import multi  # noqa: E402
from app.tuners.base import SdrDevice  # noqa: E402


class _FakeSdr(SdrDevice):
    def __init__(self, dev_id: str, name: str, driver: str, rate: int) -> None:
        self.info = SdrInfo(
            id=dev_id,
            name=name,
            driver=driver,
            min_freq=24_000_000,
            max_freq=6_000_000_000,
            sample_rate=rate,
            max_sample_rate=rate,
        )
        self.sample_rate = rate

    async def open(self) -> None:
        self.info.connected = True

    async def close(self) -> None:
        self.info.connected = False

    async def tune(self, freq: int, mode: str) -> None:
        pass

    async def read(self):
        raise NotImplementedError


class PanoramaSliceTests(unittest.TestCase):
    def _device(self, roles: dict[str, str]) -> multi.MultiDevice:
        devices = [
            _FakeSdr("fobos", "Fobos SDR A1D610000384", "fobos", 10_000_000),
            _FakeSdr("rtl0", "RTL-SDR @ 127.0.0.1:1234", "rtltcp", 3_200_000),
            _FakeSdr("hackrf", "HackRF One 0000000000000000930464dc23671017", "hackrf", 8_000_000),
            _FakeSdr("sdrplay", "SDRplay RSP 0000000001", "sdrplay", 3_200_000),
        ]
        saved = {
            "sample_rate": 10_000_000,
            "multi_overlap_percent": 25.0,
            "device_roles": dict(roles),
        }
        with mock.patch.object(multi.config, "receiver_settings", return_value=saved), \
                mock.patch.object(multi.config, "save_receiver_settings"):
            device = multi.MultiDevice(devices)
        for slot in device.slots:
            slot.connected = True
            slot.desired_rate = int(slot.device.sample_rate)
        device._center = 100_000_000
        device._layout(silent=True)
        return device

    def test_single_spectrum_receiver_owns_full_panorama(self) -> None:
        device = self._device({
            "fobos": "spectrum",
            "rtl0": "scan",
            "hackrf": "scan",
            "sdrplay": "uvd",
        })
        slices = device.panorama_slices()
        self.assertEqual(len(slices), 1)
        self.assertEqual(slices[0]["id"], "fobos")
        self.assertEqual(slices[0]["name"], "Fobos SDR A1D610000384")
        self.assertEqual(slices[0]["center_hz"], 100_000_000)
        self.assertEqual(slices[0]["span_hz"], 10_000_000)
        self.assertEqual(slices[0]["lo_hz"], 95_000_000)
        self.assertEqual(slices[0]["hi_hz"], 105_000_000)

    def test_two_spectrum_receivers_report_overlapping_clipped_slices(self) -> None:
        device = self._device({
            "fobos": "spectrum",
            "rtl0": "spectrum",
            "hackrf": "scan",
            "sdrplay": "uvd",
        })
        slices = sorted(device.panorama_slices(), key=lambda item: item["lo_hz"])
        self.assertEqual([item["id"] for item in slices], ["fobos", "rtl0"])
        # fobos 10 MS/s (9.2 MHz usable) and rtl 3.2 MS/s (2.88 MHz usable)
        # at 25 % centre overlap: layout centres +/-2.66 MHz, stitched
        # panorama half-span 4.10 MHz (fobos outer part is clipped).
        self.assertEqual(
            [(s["lo_hz"], s["hi_hz"]) for s in slices],
            [(95_900_000, 101_940_000), (101_220_000, 104_100_000)],
        )
        self.assertTrue(slices[0]["hi_hz"] > slices[1]["lo_hz"], "adjacent slices overlap")
        self.assertGreater(len(device.span_choices()), 0)

    def test_scan_only_fallback_is_labelled(self) -> None:
        device = self._device({
            "fobos": "scan",
            "rtl0": "scan",
            "hackrf": "uvd",
            "sdrplay": "uvd",
        })
        slices = device.panorama_slices()
        self.assertEqual([item["id"] for item in slices], ["fobos", "rtl0"])
        self.assertNotIn("uvd", {item["id"] for item in slices})


if __name__ == "__main__":
    unittest.main(verbosity=2)
