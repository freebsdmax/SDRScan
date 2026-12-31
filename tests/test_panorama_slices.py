# SPDX-License-Identifier: GPL-3.0-or-later
"""Panorama slice map tests: clients label which receiver owns each range."""
from __future__ import annotations

import asyncio
import ctypes
import math
import sys
import unittest
from pathlib import Path
from unittest import mock

import numpy as np

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "server" / "core"))

from app.models import SdrInfo  # noqa: E402
from app.tuners import multi  # noqa: E402
from app.tuners.base import SdrDevice  # noqa: E402


class _FakeSdr(SdrDevice):
    def __init__(
        self, dev_id: str, name: str, driver: str, rate: int, max_rate: int | None = None
    ) -> None:
        self.info = SdrInfo(
            id=dev_id,
            name=name,
            driver=driver,
            min_freq=24_000_000,
            max_freq=6_000_000_000,
            sample_rate=rate,
            max_sample_rate=max_rate or rate,
        )
        self.sample_rate = rate
        self.gain_db: float | None = None
        self.gain_calls: list[float | None] = []

    def set_gain(self, db: float | None) -> bool:
        self.gain_db = db
        self.gain_calls.append(db)
        self.info.gain_db = db
        return True

    def set_sample_rate(self, hz: int) -> bool:
        self.sample_rate = int(hz)
        self.info.sample_rate = int(hz)
        return True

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

    def test_two_spectrum_receivers_report_full_union_slices(self) -> None:
        device = self._device({
            "fobos": "spectrum",
            "rtl0": "spectrum",
            "hackrf": "scan",
            "sdrplay": "uvd",
        })
        slices = sorted(device.panorama_slices(), key=lambda item: item["lo_hz"])
        self.assertEqual([item["id"] for item in slices], ["fobos", "rtl0"])
        # fobos 10 MS/s (9.2 MHz usable) and rtl 3.2 MS/s (2.88 MHz usable)
        # at 25 % centre overlap: total union 11.36 MHz centred on 100 MHz,
        # so both complete usable slices are visible instead of clipping the
        # wider receiver to the narrower side's reach.
        self.assertEqual(
            [(s["lo_hz"], s["hi_hz"]) for s in slices],
            [(94_320_000, 103_520_000), (102_800_000, 105_680_000)],
        )
        self.assertEqual(slices[0]["span_hz"], 9_200_000)
        self.assertEqual(slices[1]["span_hz"], 2_880_000)
        self.assertTrue(slices[0]["hi_hz"] > slices[1]["lo_hz"], "adjacent slices overlap")
        self.assertEqual(round(2.0 * device._half_span), 11_360_000)
        choices = {round(item["percent"]): item["span_hz"] for item in device.span_choices()}
        self.assertEqual(choices[0], 12_080_000)
        self.assertEqual(choices[10], 11_792_000)
        self.assertEqual(choices[25], 11_360_000)
        self.assertEqual(choices[50], 10_640_000)

    def test_asymmetric_receivers_keep_full_union_width(self) -> None:
        # Fobos 50 MS/s (46 MHz usable) + HackRF 20 MS/s (18 MHz usable):
        # both complete usable slices are shown; only the configured centre
        # overlap reduces the total width (64 / 62.2 / 59.5 / 55 MHz).
        for overlap, expected in (
            (0.0, 64_000_000.0),
            (0.1, 62_200_000.0),
            (0.25, 59_500_000.0),
            (0.5, 55_000_000.0),
        ):
            xs, half = multi.compute_layout([46_000_000.0, 18_000_000.0], overlap)
            self.assertAlmostEqual(2.0 * half, expected, places=3)
            self.assertAlmostEqual(xs[0] - 23_000_000.0, -half, places=3)
            self.assertAlmostEqual(xs[1] + 9_000_000.0, half, places=3)
            overlap_hz = overlap * 18_000_000.0
            self.assertAlmostEqual(
                (xs[0] + 23_000_000.0) - (xs[1] - 9_000_000.0),
                overlap_hz,
                places=3,
            )

    def test_fobos_50_and_hackrf_20_report_full_64_mhz_panorama(self) -> None:
        saved = {
            "sample_rate": 50_000_000,
            "multi_overlap_percent": 0.0,
            "device_roles": {},
        }
        fobos = _FakeSdr("fobos", "Fobos SDR", "fobos", 50_000_000, 50_000_000)
        hackrf = _FakeSdr("hackrf", "HackRF One", "hackrf", 20_000_000, 20_000_000)
        with mock.patch.object(multi.config, "receiver_settings", return_value=saved), \
                mock.patch.object(multi.config, "save_receiver_settings"):
            device = multi.MultiDevice([fobos, hackrf])
        for slot in device.slots:
            slot.connected = True
            slot.desired_rate = int(slot.device.sample_rate)
        device._center = 125_115_600
        with mock.patch.object(multi.config, "multi_overlap_fraction", return_value=0.0):
            device._layout()
        device._update_info()
        # 46 MHz usable (Fobos) + 18 MHz usable (HackRF), no overlap.
        self.assertEqual(device.info.sample_rate, 64_000_000)
        slices = sorted(device.panorama_slices(), key=lambda item: item["lo_hz"])
        self.assertEqual(
            [(item["id"], item["lo_hz"], item["hi_hz"]) for item in slices],
            [
                ("fobos", 93_115_600, 139_115_600),
                ("hackrf", 139_115_600, 157_115_600),
            ],
        )
        choices = {round(item["percent"]): item["span_hz"] for item in device.span_choices()}
        self.assertEqual(choices[0], 64_000_000)
        self.assertEqual(choices[10], 62_200_000)
        self.assertEqual(choices[25], 59_500_000)
        self.assertEqual(choices[50], 55_000_000)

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

    def test_noise_density_is_independent_of_sample_rate(self) -> None:
        psd_slow = np.full(1024, -70.0, dtype=np.float32)
        # The same noise density in a 20 MS/s FFT has bins 8.33x wider.
        psd_fast = np.full(
            1024, -70.0 + 10.0 * math.log10(20_000_000 / 2_400_000), dtype=np.float32
        )
        slow = multi._psd_noise_density_db(psd_slow, 2_400_000.0)
        fast = multi._psd_noise_density_db(psd_fast, 20_000_000.0)
        self.assertIsNotNone(slow)
        self.assertIsNotNone(fast)
        expected = -70.0 - 10.0 * math.log10(2_400_000 / 1024)
        self.assertAlmostEqual(slow, expected, places=4)
        self.assertAlmostEqual(fast, expected, places=4)

    def test_auto_gain_aligns_all_slice_noise_floors(self) -> None:
        device = self._device({
            "fobos": "both",
            "rtl0": "both",
            "hackrf": "both",
            "sdrplay": "both",
        })
        ready = sorted(device._pano_slots(connected=True), key=lambda slot: slot.x)
        floors = {
            "rtl0": -65.0,
            "fobos": -93.0,
            "hackrf": -67.0,
            "sdrplay": -84.0,
        }
        for slot in ready:
            slot.psd_floor_db = floors[slot.device.info.id]
            slot.psd_db = np.full(1024, slot.psd_floor_db, dtype=np.float32)
            slot.psd_span_hz = float(slot.span_hz)
            slot.psd_time = 1e18
        device._gain_db = None
        device._level_offsets = None
        data, span = device._stitched_bytes(ready)
        self.assertEqual(len(data), device.spectrum_bins)
        self.assertAlmostEqual(span, 2.0 * device._half_span, places=3)
        reference = floors[ready[0].device.info.id]
        for slot in ready:
            expected = reference - floors[slot.device.info.id]
            self.assertAlmostEqual(device._level_offsets[id(slot)], expected, places=3)
        slices = {item["id"]: item for item in device.panorama_slices()}
        self.assertAlmostEqual(
            slices["sdrplay"]["level_offset_db"],
            reference - floors["sdrplay"],
            places=1,
        )
        self.assertEqual(slices["sdrplay"]["noise_floor_db"], -84.0)

        # The same floor levelling also protects manual gain mode from a
        # step between receivers with very different gain scales.
        device._gain_db = 0.0
        device._level_offsets = None
        device._stitched_bytes(ready)
        for slot in ready:
            expected = reference - floors[slot.device.info.id]
            self.assertAlmostEqual(device._level_offsets[id(slot)], expected, places=3)

    def test_sdrplay_auto_gain_sets_safe_agc_setpoint(self) -> None:
        from app.tuners import sdrplay

        device = sdrplay.SdrplayDevice()
        dev_params = sdrplay._DevParamsT()
        rx = sdrplay._RxChannelParamsT()
        params = sdrplay._DeviceParamsT()
        params.devParams = ctypes.pointer(dev_params)
        params.rxChannelA = ctypes.pointer(rx)
        device._params = ctypes.pointer(params)

        device._gain_db = None
        device._gain_fields()
        gain = rx.tunerParams.gain
        self.assertEqual(rx.ctrlParams.agc.enable, sdrplay._AGC_50HZ)
        self.assertEqual(rx.ctrlParams.agc.setPoint_dBfs, sdrplay._AGC_SETPOINT_DBFS)
        self.assertEqual(gain.minGr, sdrplay._MIN_GR_NORMAL)
        self.assertEqual(gain.gRdB, 40)

        device._gain_db = 25.0
        device._gain_fields()
        self.assertEqual(rx.ctrlParams.agc.enable, 0)
        self.assertEqual(rx.ctrlParams.agc.setPoint_dBfs, sdrplay._AGC_SETPOINT_DBFS)
        self.assertEqual(gain.minGr, sdrplay._MIN_GR_NORMAL)
        self.assertEqual(gain.gRdB, int(round(59.0 - 25.0 * 39.0 / 50.0)))


class DevicePreferenceTests(unittest.TestCase):
    def _saved(self) -> dict:
        return {
            "sample_rate": 2_400_000,
            "multi_overlap_percent": 25.0,
            "device_roles": {},
            "device_rates": {},
            "device_gains": {},
        }

    def test_per_device_rates_are_saved_and_restored(self) -> None:
        saved = self._saved()

        def save(patch: dict) -> None:
            saved.update(patch)

        with mock.patch.object(multi.config, "receiver_settings", side_effect=lambda: saved), \
                mock.patch.object(multi.config, "save_receiver_settings", side_effect=save):
            fobos = _FakeSdr("fobos-serial", "Fobos SDR", "fobos", 10_000_000)
            hackrf = _FakeSdr(
                "hackrf-serial", "HackRF One", "hackrf", 8_000_000, 20_000_000
            )
            device = multi.MultiDevice([fobos, hackrf])
            for slot in device.slots:
                slot.connected = True
                slot.desired_rate = int(slot.device.sample_rate)
            device._opened = True
            self.assertTrue(asyncio.run(device.set_sample_rate(20_000_000)))
            self.assertEqual(saved["device_rates"].get("fobos-serial"), 10_000_000)
            self.assertEqual(saved["device_rates"].get("hackrf-serial"), 10_000_000)
            self.assertTrue(asyncio.run(
                device.set_device_config("hackrf-serial", sample_rate=20_000_000)
            ))
            self.assertEqual(saved["device_rates"].get("fobos-serial"), 10_000_000)
            self.assertEqual(saved["device_rates"].get("hackrf-serial"), 20_000_000)

            fobos2 = _FakeSdr("fobos-serial", "Fobos SDR", "fobos", 10_000_000)
            hackrf2 = _FakeSdr(
                "hackrf-serial", "HackRF One", "hackrf", 8_000_000, 20_000_000
            )
            restored = multi.MultiDevice([fobos2, hackrf2])
            for slot in restored.slots:
                slot.connected = True
            asyncio.run(restored._apply_initial_rates())
            self.assertEqual(restored.slots[0].desired_rate, 10_000_000)
            self.assertEqual(restored.slots[1].desired_rate, 20_000_000)
            self.assertEqual(hackrf2.sample_rate, 20_000_000)

    def test_per_device_gain_is_saved_and_restored(self) -> None:
        saved = self._saved()

        def save(patch: dict) -> None:
            saved.update(patch)

        with mock.patch.object(multi.config, "receiver_settings", side_effect=lambda: saved), \
                mock.patch.object(multi.config, "save_receiver_settings", side_effect=save):
            fobos = _FakeSdr("fobos-serial", "Fobos SDR", "fobos", 10_000_000)
            hackrf = _FakeSdr(
                "hackrf-serial", "HackRF One", "hackrf", 8_000_000, 20_000_000
            )
            device = multi.MultiDevice([fobos, hackrf])
            for slot in device.slots:
                slot.connected = True
            self.assertTrue(asyncio.run(device.set_gain(28.0)))
            self.assertEqual(saved["device_gains"].get("fobos-serial"), 28.0)
            self.assertEqual(saved["device_gains"].get("hackrf-serial"), 28.0)
            saved["device_gains"]["hackrf-serial"] = 31.5

            fobos2 = _FakeSdr("fobos-serial", "Fobos SDR", "fobos", 10_000_000)
            hackrf2 = _FakeSdr(
                "hackrf-serial", "HackRF One", "hackrf", 8_000_000, 20_000_000
            )
            restored = multi.MultiDevice([fobos2, hackrf2])
            for slot in restored.slots:
                slot.connected = True
            asyncio.run(restored._apply_saved_gains())
            self.assertEqual(fobos2.gain_db, 28.0)
            self.assertEqual(hackrf2.gain_db, 31.5)
            # Mixed per-device manual gains -> no single manual value to show.
            self.assertIsNone(restored.info.gain_db)

            # Single receiver with a remembered manual gain must report it to
            # clients after a restart (otherwise the UI shows "auto").
            saved_single = {"device_gains": {"fobos-serial": 19.5}}
            fobos3 = _FakeSdr("fobos-serial", "Fobos SDR", "fobos", 10_000_000)
            single = multi.MultiDevice([fobos3])
            single.slots[0].connected = True
            with mock.patch.object(
                multi.config, "receiver_settings", side_effect=lambda: saved_single
            ):
                asyncio.run(single._apply_saved_gains())
            self.assertEqual(fobos3.gain_db, 19.5)
            self.assertEqual(single.info.gain_db, 19.5)

            saved_zero = {"device_gains": {"fobos-serial": 0.0}}
            fobos4 = _FakeSdr("fobos-serial", "Fobos SDR", "fobos", 10_000_000)
            single_zero = multi.MultiDevice([fobos4])
            single_zero.slots[0].connected = True
            with mock.patch.object(
                multi.config, "receiver_settings", side_effect=lambda: saved_zero
            ):
                asyncio.run(single_zero._apply_saved_gains())
            self.assertEqual(fobos4.gain_db, 0.0)
            self.assertEqual(single_zero.info.gain_db, 0.0)

    def test_empty_multi_device_accepts_hot_add_and_direct_rtl_hotplug(self) -> None:
        saved = self._saved()
        with mock.patch.object(multi.config, "receiver_settings", side_effect=lambda: saved):
            device = multi.MultiDevice([])
            self.assertEqual(device.slots, [])
            device._closed = True
            rtl = _FakeSdr("rtlsdr0", "RTL-SDR", "rtlsdr", 2_400_000, 3_200_000)
            self.assertTrue(asyncio.run(device.add_device(rtl)))
            self.assertEqual([s.device.info.id for s in device.slots], ["rtlsdr0"])

            from app.tuners import discovery
            manager = type("Manager", (), {"entries": []})()
            with mock.patch.object(
                discovery, "library_path", return_value="librtlsdr.dll"
            ):
                watcher = discovery.AutoDiscovery(multi.MultiDevice([]), manager)
            self.assertTrue(watcher._direct_rtl)
            with mock.patch.object(
                discovery, "_enumerate_usb_counts", return_value=(1, 0, 0, 0)
            ), mock.patch.object(
                discovery,
                "RtlSdrDevice",
                side_effect=lambda **kw: _FakeSdr(
                    kw["dev_id"], "RTL-SDR Generic RTL2832U OEM", "rtlsdr",
                    kw.get("sample_rate") or 2_400_000, 3_200_000,
                ),
            ):
                asyncio.run(watcher._scan_once())
            self.assertEqual(
                [s.device.info.id for s in watcher.device.slots], ["rtlsdr0"]
            )

    def test_hotplug_keeps_slots_on_enumeration_error_and_drops_placeholders(self) -> None:
        from app.tuners import discovery

        saved = self._saved()
        manager = type("Manager", (), {"entries": []})()
        with mock.patch.object(multi.config, "receiver_settings", side_effect=lambda: saved):
            # 1) Enumeration failure must never be read as "unplugged".
            live = _FakeSdr("hackrf-S1", "HackRF One S1", "hackrf", 8_000_000)
            device = multi.MultiDevice([live])
            watcher = discovery.AutoDiscovery(device, manager)
            with mock.patch.object(discovery, "_enumerate_usb_counts", return_value=None):
                asyncio.run(watcher._scan_once())
                asyncio.run(watcher._scan_once())
            self.assertEqual([s.device.info.id for s in device.slots], ["hackrf-S1"])

            # 2) A waiting placeholder is removed as soon as the real serial is
            # enumerated, so only one slot owns the HackRF.
            wait = _FakeSdr("hackrf-wait1", "HackRF One", "hackrf", 8_000_000)
            device2 = multi.MultiDevice([wait])
            watcher2 = discovery.AutoDiscovery(device2, manager)
            with mock.patch.object(
                discovery, "_enumerate_usb_counts", return_value=(0, 0, 0, 1)
            ), mock.patch.object(
                discovery,
                "list_hackrf_devices",
                return_value=[{"index": 0, "serial": "S1"}],
            ), mock.patch.object(
                discovery,
                "HackrfDevice",
                side_effect=lambda **kw: _FakeSdr(
                    kw["dev_id"], "HackRF One S1", "hackrf", 8_000_000
                ),
            ):
                asyncio.run(watcher2._scan_once())
            self.assertEqual([s.device.info.id for s in device2.slots], ["hackrf-S1"])

            # 3) An empty libhackrf list with a present live slot must not add
            # a second waiting placeholder for the same receiver.
            with mock.patch.object(
                discovery, "_enumerate_usb_counts", return_value=(0, 0, 0, 1)
            ), mock.patch.object(discovery, "list_hackrf_devices", return_value=[]):
                asyncio.run(watcher2._scan_once())
            self.assertEqual([s.device.info.id for s in device2.slots], ["hackrf-S1"])

    def test_b200_replug_overcount_does_not_churn_placeholders(self) -> None:
        from app.tuners import discovery

        saved = self._saved()
        manager = type("Manager", (), {"entries": []})()
        with mock.patch.object(multi.config, "receiver_settings", side_effect=lambda: saved):
            # Windows PnP may report 2 B200 entries for one physical receiver
            # right after a replug.  A connected real slot must stay alone.
            live = _FakeSdr("b200-S1", "USRP B200mini", "b200", 56_000_000)
            live.info.connected = True
            device = multi.MultiDevice([live])
            device.slots[0].connected = True
            watcher = discovery.AutoDiscovery(device, manager)
            with mock.patch.object(
                discovery, "_enumerate_usb_counts", return_value=(0, 0, 0, 0, 2)
            ), mock.patch.object(
                discovery,
                "list_b200_devices",
                return_value=[{"index": 0, "serial": "S1"}],
            ):
                asyncio.run(watcher._scan_once())
                asyncio.run(watcher._scan_once())
            self.assertEqual([s.device.info.id for s in device.slots], ["b200-S1"])

            # A placeholder that is still opening (not connected yet) must not
            # be removed/recreated on every scan.
            wait = _FakeSdr("b200-wait1", "USRP B200mini", "b200", 56_000_000)
            device2 = multi.MultiDevice([wait])
            watcher2 = discovery.AutoDiscovery(device2, manager)
            with mock.patch.object(
                discovery, "_enumerate_usb_counts", return_value=(0, 0, 0, 0, 2)
            ), mock.patch.object(discovery, "list_b200_devices", return_value=[]):
                asyncio.run(watcher2._scan_once())
                asyncio.run(watcher2._scan_once())
            self.assertEqual(
                [s.device.info.id for s in device2.slots], ["b200-wait1"]
            )

    def test_separate_gain_profiles_for_hackrf_and_fobos(self) -> None:
        from app.tuners.fobos import FobosDevice
        from app.tuners.hackrf import HackrfDevice

        saved = self._saved()
        saved["device_gain_profiles"] = {}

        def save(patch: dict) -> None:
            saved.update(patch)

        with mock.patch.object(multi.config, "receiver_settings", side_effect=lambda: saved), \
                mock.patch.object(multi.config, "save_receiver_settings", side_effect=save):
            h = HackrfDevice(dev_id="hackrf-test", sample_rate=8_000_000)
            f = FobosDevice(dev_id="fobos-test", sample_rate=8_000_000)
            device = multi.MultiDevice([h, f])
            self.assertTrue(asyncio.run(device.set_device_gain_profile(
                "hackrf-test", lna_db=16, vga_db=20, amp=True
            )))
            self.assertTrue(asyncio.run(device.set_device_gain_profile(
                "fobos-test", lna_db=16, vga_db=10, amp=True
            )))
            self.assertEqual(saved["device_gain_profiles"]["hackrf-test"]["lna"], 16.0)
            self.assertEqual(saved["device_gain_profiles"]["hackrf-test"]["vga"], 20.0)
            self.assertTrue(saved["device_gain_profiles"]["hackrf-test"]["amp"])
            desc = device.describe_devices()
            self.assertEqual(desc[0]["lna_db"], 16.0)
            self.assertEqual(desc[0]["vga_db"], 20.0)
            self.assertTrue(desc[0]["amp"])
            self.assertEqual(desc[1]["lna_choices"], [0.0, 16.0, 33.0])
            self.assertEqual(desc[1]["vga_db"], 10.0)
            self.assertFalse(desc[1]["amp_supported"])

            h2 = HackrfDevice(dev_id="hackrf-test", sample_rate=8_000_000)
            f2 = FobosDevice(dev_id="fobos-test", sample_rate=8_000_000)
            restored = multi.MultiDevice([h2, f2])
            for slot in restored.slots:
                slot.connected = True
            asyncio.run(restored._apply_saved_gains())
            hp = h2.gain_profile()
            fp = f2.gain_profile()
            self.assertEqual((hp["lna_db"], hp["vga_db"], hp["amp"]), (16.0, 20.0, True))
            self.assertEqual((fp["lna_db"], fp["vga_db"], fp["amp"]), (16.0, 10.0, False))

    def test_hardware_options_saved_restored_and_exposed(self) -> None:
        from app.tuners.fobos import FobosDevice
        from app.tuners.hackrf import HackrfDevice
        from app.tuners.rtlsdr import RtlSdrDevice

        saved = self._saved()
        saved["device_options"] = {}

        def save(patch: dict) -> None:
            saved.update(patch)

        with mock.patch.object(multi.config, "receiver_settings", side_effect=lambda: saved), \
                mock.patch.object(multi.config, "save_receiver_settings", side_effect=save):
            h = HackrfDevice(dev_id="hackrf-opt", sample_rate=8_000_000)
            f = FobosDevice(dev_id="fobos-opt", sample_rate=8_000_000)
            r = RtlSdrDevice(dev_id="rtlsdr-opt", index=0, sample_rate=2_400_000)
            device = multi.MultiDevice([h, f, r])
            for slot in device.slots:
                slot.connected = True
            self.assertTrue(asyncio.run(device.set_device_option("hackrf-opt", "bias_tee", True)))
            self.assertTrue(asyncio.run(device.set_device_option(
                "hackrf-opt", "baseband_filter_hz", 10_000_000
            )))
            self.assertTrue(asyncio.run(device.set_device_option(
                "fobos-opt", "baseband_filter_hz", 8_000_000
            )))
            self.assertTrue(asyncio.run(device.set_device_option("rtlsdr-opt", "ppm", -3)))
            self.assertTrue(asyncio.run(device.set_device_option("rtlsdr-opt", "bias_tee", True)))
            self.assertTrue(asyncio.run(device.set_device_option("rtlsdr-opt", "offset_tuning", True)))
            self.assertTrue(asyncio.run(device.set_device_option("rtlsdr-opt", "direct_sampling", 2)))
            self.assertTrue(asyncio.run(device.set_device_option("rtlsdr-opt", "digital_agc", True)))
            desc = {item["id"]: item for item in device.describe_devices()}
            self.assertTrue(desc["hackrf-opt"]["bias_tee_supported"])
            self.assertTrue(desc["hackrf-opt"]["bias_tee"])
            self.assertEqual(desc["hackrf-opt"]["baseband_filter_hz"], 10_000_000)
            self.assertIn(10_000_000, desc["hackrf-opt"]["baseband_filter_choices"])
            self.assertTrue(desc["fobos-opt"]["baseband_filter_supported"])
            self.assertEqual(desc["fobos-opt"]["baseband_filter_hz"], 8_000_000)
            self.assertIn(8_000_000, desc["fobos-opt"]["baseband_filter_choices"])
            self.assertEqual(desc["rtlsdr-opt"]["ppm"], -3)
            self.assertTrue(desc["rtlsdr-opt"]["bias_tee"])
            self.assertTrue(desc["rtlsdr-opt"]["offset_tuning"])
            self.assertEqual(desc["rtlsdr-opt"]["direct_sampling"], 2)
            self.assertTrue(desc["rtlsdr-opt"]["digital_agc"])
            self.assertIn("hackrf-opt", saved["device_options"])
            self.assertIn("fobos-opt", saved["device_options"])
            self.assertIn("rtlsdr-opt", saved["device_options"])
            # Auto baseband filter is saved as null.
            self.assertTrue(asyncio.run(device.set_device_option(
                "hackrf-opt", "baseband_filter_hz", None
            )))
            self.assertIsNone(saved["device_options"]["hackrf-opt"]["baseband_filter_hz"])

            h2 = HackrfDevice(dev_id="hackrf-opt", sample_rate=8_000_000)
            f2 = FobosDevice(dev_id="fobos-opt", sample_rate=8_000_000)
            r2 = RtlSdrDevice(dev_id="rtlsdr-opt", index=0, sample_rate=2_400_000)
            restored = multi.MultiDevice([h2, f2, r2])
            for slot in restored.slots:
                slot.connected = True
            asyncio.run(restored._apply_saved_gains())
            self.assertIsNone(h2.hardware_options()["baseband_filter_hz"])
            self.assertTrue(h2.hardware_options()["bias_tee"])
            self.assertEqual(f2.hardware_options()["baseband_filter_hz"], 8_000_000)
            ropts = r2.hardware_options()
            self.assertEqual(ropts["ppm"], -3)
            self.assertTrue(ropts["bias_tee"])
            self.assertTrue(ropts["offset_tuning"])
            self.assertEqual(ropts["direct_sampling"], 2)
            self.assertTrue(ropts["digital_agc"])

            # Invalid option values are rejected without corrupting state.
            self.assertFalse(asyncio.run(device.set_device_option("hackrf-opt", "baseband_filter_hz", "bad")))
            self.assertFalse(asyncio.run(device.set_device_option("rtlsdr-opt", "ppm", 5000)))
            self.assertFalse(asyncio.run(device.set_device_option("rtlsdr-opt", "direct_sampling", 9)))

    def test_b200_gain_antenna_and_filter_saved_restored_and_exposed(self) -> None:
        import os as _os
        from app.tuners import b200 as b200_mod
        from app.tuners.b200 import B200Device
        default_frames = b200_mod.B200_DEFAULT_NUM_RECV_FRAMES
        default_size = b200_mod.B200_DEFAULT_RECV_FRAME_SIZE
        test_size = 12280 if _os.name == "nt" else 16360

        saved = self._saved()
        saved["device_gain_profiles"] = {}
        saved["device_options"] = {}

        def save(patch: dict) -> None:
            saved.update(patch)

        with mock.patch.object(multi.config, "receiver_settings", side_effect=lambda: saved), \
                mock.patch.object(multi.config, "save_receiver_settings", side_effect=save):
            # Full B200mini range stays available by default (1–56 MS/s).
            self.assertEqual(
                B200Device(dev_id="b200-cap", sample_rate=56_000_000).sample_rate,
                56_000_000,
            )
            b = B200Device(
                dev_id="b200-test", sample_rate=8_000_000, gain=40.0,
                serial="32794A5", antenna="RX2",
            )
            # Platform-safe USB defaults: 16x8176 on Windows, 256x16384 on Linux.
            self.assertEqual(b.hardware_options()["wire_format"], "sc12")
            self.assertEqual(b.hardware_options()["num_recv_frames"], default_frames)
            self.assertEqual(b.hardware_options()["recv_frame_size"], default_size)
            self.assertIn("otw_format=sc12", b._effective_uhd_args())
            self.assertIn(f"num_recv_frames={default_frames}", b._effective_uhd_args())
            self.assertIn(f"recv_frame_size={default_size}", b._effective_uhd_args())
            device = multi.MultiDevice([b])
            slot = device.slots[0]
            slot.connected = True
            self.assertTrue(asyncio.run(device.set_device_gain_profile(
                "b200-test", lna_db=55, vga_db=0, amp=False
            )))
            self.assertTrue(asyncio.run(device.set_device_option(
                "b200-test", "antenna", "TX/RX"
            )))
            self.assertTrue(asyncio.run(device.set_device_option(
                "b200-test", "baseband_filter_hz", 16_000_000
            )))
            self.assertEqual(saved["device_gain_profiles"]["b200-test"]["lna"], 55.0)
            self.assertEqual(saved["device_options"]["b200-test"]["antenna"], "TX/RX")
            self.assertEqual(
                saved["device_options"]["b200-test"]["baseband_filter_hz"], 16_000_000
            )
            desc = device.describe_devices()[0]
            self.assertEqual(desc["lna_db"], 55.0)
            self.assertFalse(desc["vga_supported"])
            self.assertFalse(desc["amp_supported"])
            self.assertEqual(desc["lna_choices"], [float(x) for x in range(0, 77)])
            self.assertTrue(desc["antenna_supported"])
            self.assertEqual(desc["antenna"], "TX/RX")
            self.assertTrue(desc["baseband_filter_supported"])
            self.assertEqual(desc["baseband_filter_hz"], 16_000_000)
            self.assertIn(16_000_000, desc["baseband_filter_choices"])

            b2 = B200Device(
                dev_id="b200-test", sample_rate=8_000_000, gain=40.0,
                serial="32794A5", antenna="RX2",
            )
            restored = multi.MultiDevice([b2])
            restored.slots[0].connected = True
            asyncio.run(restored._apply_saved_gains())
            gp = b2.gain_profile()
            opts = b2.hardware_options()
            self.assertEqual(gp["lna_db"], 55.0)
            self.assertFalse(gp["vga_supported"])
            self.assertEqual(opts["antenna"], "TX/RX")
            self.assertEqual(opts["baseband_filter_hz"], 16_000_000)

            self.assertFalse(asyncio.run(device.set_device_option(
                "b200-test", "antenna", "BAD"
            )))
            self.assertFalse(asyncio.run(device.set_device_option(
                "b200-test", "baseband_filter_hz", 100_000
            )))
            self.assertFalse(asyncio.run(device.set_device_option(
                "b200-test", "baseband_filter_hz", "bad"
            )))
            # UHD USB stream/buffer parameters are exposed and persisted too.
            self.assertTrue(asyncio.run(device.set_device_option(
                "b200-test", "wire_format", "sc8"
            )))
            self.assertTrue(asyncio.run(device.set_device_option(
                "b200-test", "num_recv_frames", 256
            )))
            self.assertTrue(asyncio.run(device.set_device_option(
                "b200-test", "recv_frame_size", test_size
            )))
            desc2 = device.describe_devices()[0]
            self.assertEqual(desc2["wire_format"], "sc8")
            self.assertEqual(desc2["wire_format_options"], ["sc16", "sc12", "sc8"])
            self.assertEqual(desc2["num_recv_frames"], 256)
            self.assertEqual(desc2["recv_frame_size"], test_size)
            self.assertEqual(saved["device_options"]["b200-test"]["wire_format"], "sc8")
            self.assertEqual(saved["device_options"]["b200-test"]["num_recv_frames"], 256)
            self.assertEqual(saved["device_options"]["b200-test"]["recv_frame_size"], test_size)
            self.assertIn("otw_format=sc8", b._effective_uhd_args())
            self.assertIn("num_recv_frames=256", b._effective_uhd_args())
            self.assertFalse(asyncio.run(device.set_device_option(
                "b200-test", "wire_format", "sc99"
            )))
            self.assertFalse(asyncio.run(device.set_device_option(
                "b200-test", "num_recv_frames", 0
            )))
            if _os.name == "nt":
                self.assertFalse(asyncio.run(device.set_device_option(
                    "b200-test", "recv_frame_size", 16360
                )))
            self.assertIn(512, desc2["num_recv_frames_options"])
            self.assertIn(1024, desc2["num_recv_frames_options"])
            self.assertTrue(asyncio.run(device.set_device_option(
                "b200-test", "num_recv_frames", None
            )))
            # Auto resets to the platform-safe USB ring.
            self.assertEqual(device.describe_devices()[0]["num_recv_frames"], default_frames)
            self.assertTrue(asyncio.run(device.set_device_option(
                "b200-test", "recv_frame_size", None
            )))
            self.assertEqual(device.describe_devices()[0]["recv_frame_size"], default_size)
            self.assertIn(f"num_recv_frames={default_frames}", b._effective_uhd_args())
            self.assertIn(f"recv_frame_size={default_size}", b._effective_uhd_args())


if __name__ == "__main__":
    unittest.main(verbosity=2)
