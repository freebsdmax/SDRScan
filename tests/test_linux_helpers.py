# SPDX-License-Identifier: GPL-3.0-or-later
"""Unit tests for shared Python helpers used by the Linux client/server GUI.

Run from the repository root:
    python tests/test_linux_helpers.py
"""
from __future__ import annotations

import json
import math
import struct
import sys
import tempfile
import threading
import unittest
import wave
from array import array
from datetime import datetime
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import parse_qs, urlparse
import base64

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "shared"))
sys.path.insert(0, str(ROOT / "client" / "linux" / "sdrscan_gtk"))
sys.path.insert(0, str(ROOT / "server" / "linux" / "sdrscan_server_gtk"))

import analysis  # noqa: E402
import audio_filter  # noqa: E402
import live_filter  # noqa: E402
import iq_api  # noqa: E402
import local_iq  # noqa: E402
import logic as server_logic  # noqa: E402
import proscan  # noqa: E402


CSV_SAMPLE = '''ProScan

Date Generated: 13/12/26  15:30:00
Scanner Type: SDS200
Database File: test.cfg

Channel Name,Avoid,Frequency
"Tower, Main","Off","112.300000"
"Ground","On","118.900000"
"Marine 16","Off","156.800000"
'''

HTML_SAMPLE = '''<html><body>
<table><tr><th>Channel Name</th><th>Avoid</th><th>Frequency</th></tr>
<tr><td>Tower, Main</td><td>Off</td><td>112.300000</td></tr>
<tr><td>Ground</td><td>On</td><td>118.900000</td></tr>
<tr><td>Marine 16</td><td>Off</td><td>156.800000</td></tr>
</table></body></html>
'''


class ProScanTests(unittest.TestCase):
    def test_import_csv(self):
        channels = proscan.import_channels(CSV_SAMPLE)
        self.assertEqual(len(channels), 3)
        self.assertEqual(channels[0].name, "Tower, Main")
        self.assertEqual(channels[0].frequency_hz, 112_300_000)
        self.assertFalse(channels[0].avoid)
        self.assertTrue(channels[1].avoid)

    def test_import_html_matches_csv(self):
        csv_channels = proscan.import_channels(CSV_SAMPLE)
        html_channels = proscan.import_channels(HTML_SAMPLE)
        self.assertEqual(csv_channels, html_channels)

    def test_export_roundtrip_csv_and_html(self):
        channels = proscan.import_channels(CSV_SAMPLE)
        when = datetime(2026, 12, 13, 15, 30, 0)
        with tempfile.TemporaryDirectory() as tmp:
            for ext in ("csv", "html"):
                path = Path(tmp) / f"out.{ext}"
                proscan.export_channels(path, "test", channels, when)
                raw = path.read_bytes()
                self.assertTrue(raw.startswith(b"\xef\xbb\xbf"), "UTF-8 BOM expected")
                back = proscan.import_channels(path)
                self.assertEqual(back, channels, ext)

    def test_expand_covers_merge(self):
        entries = [
            {"kind": "freq", "freq": 145_500_000, "name": "VHF"},
            {
                "kind": "range", "start": 446_006_250, "end": 446_031_250,
                "step": 12_500, "name": "dPMR", "enabled": True,
            },
            {"kind": "range", "start": 10, "end": 5, "step": 1000},
        ]
        channels, skipped = proscan.expand(entries)
        self.assertEqual(skipped, 1)
        self.assertEqual(len(channels), 4)
        self.assertEqual(channels[0].name, "VHF")
        self.assertEqual(channels[1].name, "dPMR 446.0063")
        self.assertEqual(channels[1].frequency_hz, 446_006_250)
        self.assertTrue(proscan.covers(entries, 446_018_750))
        self.assertFalse(proscan.covers(entries, 446_011_250))
        self.assertTrue(proscan.covers(entries, 145_500_000))

        imported = [
            proscan.ProScanChannel("New", 145_500_000, False),
            proscan.ProScanChannel("New2", 121_500_000, True),
        ]
        added, count, duplicates = proscan.merge_import(entries, imported)
        self.assertEqual(count, 1)
        self.assertEqual(duplicates, 1)
        self.assertEqual(added[0]["freq"], 121_500_000)
        self.assertEqual(added[0]["mode"], "am")
        self.assertFalse(added[0]["enabled"])

    def test_guess_mode_boundaries(self):
        self.assertEqual(proscan.guess_mode(108_000_000), "am")
        self.assertEqual(proscan.guess_mode(137_000_000), "am")
        self.assertEqual(proscan.guess_mode(137_100_000), "nfm")
        self.assertEqual(proscan.guess_mode(225_000_000), "am")
        self.assertEqual(proscan.guess_mode(400_100_000), "nfm")

    def test_invalid_input_raises(self):
        with self.assertRaises(ValueError):
            proscan.import_channels("nothing useful here")


def _write_wav(path: Path, rate: int, channels: int, frames: list[list[int]], width: int = 2):
    with wave.open(str(path), "wb") as writer:
        writer.setnchannels(channels)
        writer.setsampwidth(width)
        writer.setframerate(rate)
        if channels == 1:
            data = b"".join(struct.pack("<h", f[0]) for f in frames)
        else:
            data = b"".join(struct.pack("<" + "h" * channels, *f) for f in frames)
        writer.writeframes(data)


class AnalysisTests(unittest.TestCase):
    def test_read_wav_mono_and_stereo(self):
        with tempfile.TemporaryDirectory() as tmp:
            mono = Path(tmp) / "mono.wav"
            stereo = Path(tmp) / "stereo.wav"
            frames = [[int(12000 * math.sin(2 * math.pi * 1000 * i / 16000))] for i in range(800)]
            _write_wav(mono, 16000, 1, frames)
            _write_wav(stereo, 16000, 2, [f * 2 for f in frames])
            a = analysis.read_wav_pcm16(mono)
            b = analysis.read_wav_pcm16(stereo)
            self.assertEqual(a.sample_rate, 16000)
            self.assertEqual(a.channels, 1)
            self.assertEqual(b.channels, 2)
            self.assertAlmostEqual(a.duration_s, 0.05, places=5)
            self.assertEqual(len(a.samples), len(b.samples))
            for x, y in zip(a.samples[:100], b.samples[:100]):
                self.assertLessEqual(abs(x - y), 1)
            self.assertGreater(a.peak_db, -20.0)
            self.assertGreater(a.rms_db, -30.0)

    def test_bad_wav_rejected(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "bad.wav"
            with wave.open(str(path), "wb") as writer:
                writer.setnchannels(1)
                writer.setsampwidth(1)
                writer.setframerate(8000)
                writer.writeframes(b"\x80" * 100)
            with self.assertRaises(ValueError):
                analysis.read_wav_pcm16(path)

    def test_waveform_and_spectrogram_numpy_vs_python(self):
        rate = 16000
        samples = analysis.array("h", [int(20000 * math.sin(2 * math.pi * 1000 * i / rate)) for i in range(4096)])
        columns = analysis.waveform_columns(samples, 64)
        self.assertEqual(len(columns), 64)
        self.assertLess(min(c[0] for c in columns), -0.4)
        self.assertGreater(max(c[1] for c in columns), 0.4)

        fft = 256
        width, height = 48, 24
        np_backup = analysis._np
        try:
            analysis._np = None
            pure = analysis.build_spectrogram(samples, fft, width, height)
            if np_backup is not None:
                analysis._np = np_backup
                fast = analysis.build_spectrogram(samples, fft, width, height)
                self.assertEqual(len(fast), width * height)
                diffs = [abs(a - b) for a, b in zip(fast, pure)]
                self.assertLessEqual(max(diffs), 1)
            else:
                fast = pure
            self.assertEqual(len(fast), width * height)
            # The 1 kHz tone at Fs=16 kHz must light up a row ~1/8 from the bottom.
            peak_row = max(
                range(height),
                key=lambda y: sum(fast[y * width + x] for x in range(width)),
            )
            self.assertGreaterEqual(peak_row, height * 5 // 8)
            self.assertLessEqual(peak_row, height * 7 // 8)
            lut = analysis.build_lut(1.0, 0.0)
            bgrx = analysis.spectrogram_to_bgrx(fast, width, height, lut)
            self.assertEqual(len(bgrx), width * height * 4)
        finally:
            analysis._np = np_backup

    def test_format_time_and_lut(self):
        self.assertEqual(analysis.format_time(0), "0:00.0")
        self.assertEqual(analysis.format_time(75.25), "1:15.2")
        self.assertEqual(analysis.format_time(-5), "0:00.0")
        lut = analysis.build_lut(1.0, 0.0)
        self.assertEqual(lut[0], 0)
        self.assertEqual(lut[255], 255)
        lut = analysis.build_lut(2.0, 0.25)
        self.assertEqual(lut[64], 0)
        self.assertEqual(lut[255], 255)


class _FakeIqHandler(BaseHTTPRequestHandler):
    requests_seen: list[tuple[str, str, dict]] = []

    def log_message(self, *args):  # noqa: D401
        return

    def _handle(self):
        parsed = urlparse(self.path)
        type(self).requests_seen.append((self.command, parsed.path, parse_qs(parsed.query)))
        if parsed.path == "/api/iq/recordings":
            body = json.dumps([
                {"id": "r1", "name": "a.cu8", "center_freq": 2_400_000.0, "sample_rate": 2_400_000.0,
                 "duration_s": 65.4, "size_bytes": 12_345_678.0, "created_at": "2026-12-13T12:30:00+00:00"}
            ]).encode()
            self.send_response(200)
        elif parsed.path == "/api/iq/rec1/spectrum":
            body = json.dumps({"iq_id": "rec1", "fft": 512, "data": ""}).encode()
            self.send_response(200)
        elif parsed.path == "/api/iq/bad":
            body = json.dumps({"detail": "IQ сесія не знайдена"}).encode()
            self.send_response(404)
        elif parsed.path == "/api/iq/rec1/audio":
            body = b"\x01\x02\x03\x04"
            self.send_response(200)
        elif parsed.path == "/api/iq/open":
            length = int(self.headers.get("Content-Length") or 0)
            payload = self.rfile.read(length)
            body = json.dumps({"iq_id": "up1", "samples": len(payload) // 2}).encode()
            self.send_response(200)
        elif parsed.path == "/api/iq/recordings/upload":
            length = int(self.headers.get("Content-Length") or 0)
            payload = self.rfile.read(length)
            query = parse_qs(parsed.query)
            body = json.dumps({
                "id": (query.get("id") or ["uploaded"])[0] or "uploaded",
                "name": (query.get("name") or ["upload.cu8"])[0],
                "file": (query.get("name") or ["upload.cu8"])[0],
                "sample_rate": float((query.get("sample_rate") or ["2400000"])[0]),
                "center_freq": float((query.get("center_freq") or ["0"])[0]),
                "size_bytes": len(payload),
                "samples": len(payload) // 2,
            }).encode()
            self.send_response(200)
        elif parsed.path == "/api/iq/recordings/r1/file":
            body = b"\x01\x02" * 256
            self.send_response(200)
        else:
            body = b"{}"
            self.send_response(200)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    do_GET = _handle
    do_POST = _handle
    do_DELETE = _handle


class IqApiTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.server = ThreadingHTTPServer(("127.0.0.1", 0), _FakeIqHandler)
        cls.thread = threading.Thread(target=cls.server.serve_forever, daemon=True)
        cls.thread.start()
        cls.base = f"http://127.0.0.1:{cls.server.server_address[1]}"

    @classmethod
    def tearDownClass(cls):
        cls.server.shutdown()
        cls.server.server_close()

    def setUp(self):
        _FakeIqHandler.requests_seen.clear()

    def test_formatting(self):
        self.assertEqual(iq_api.normalize_base_url("127.0.0.1:47391/"), "http://127.0.0.1:47391")
        label = iq_api.format_iq_recording({
            "name": "a.cu8", "created_at": "2026-12-13T12:30:00+00:00",
            "center_freq": 2_400_000.0, "sample_rate": 2_400_000.0,
            "duration_s": 65.4, "size_bytes": 12_345_678.0,
        })
        self.assertIn("1.2000–3.6000 МГц", label)
        self.assertIn("2.40 МГц/с", label)
        self.assertIn("1:05.4", label)
        sig = iq_api.format_iq_scan_signal(
            {"offset_hz": -30_000.0, "freq_hz": 2_370_000.0, "db": 18.25, "bandwidth_hz": 12_500.0},
            2_400_000.0,
        )
        self.assertEqual(sig, "2.3700 МГц  +18.2 дБ  ~12.5 кГц")

    def test_requests_and_errors(self):
        api = iq_api.IqApi(self.base)
        items = api.list_recordings()
        self.assertEqual(items[0]["id"], "r1")
        data = api.spectrum("rec1", 1.25, 512, 4, False)
        self.assertEqual(data["fft"], 512)
        method, path, query = _FakeIqHandler.requests_seen[-1]
        self.assertEqual((method, path), ("GET", "/api/iq/rec1/spectrum"))
        self.assertEqual(query["time"], ["1.250"])
        self.assertEqual(query["fft"], ["512"])
        self.assertEqual(query["avg"], ["4"])
        self.assertEqual(query["flatten"], ["false"])

        audio = api.audio("rec1", 0.5, 1.0, -12500.123, "nfm", 12500.0)
        self.assertEqual(audio, b"\x01\x02\x03\x04")
        _, _, audio_q = _FakeIqHandler.requests_seen[-1]
        self.assertEqual(audio_q["bw"], ["12500.00"])
        self.assertEqual(audio_q["mode"], ["nfm"])

        with self.assertRaises(iq_api.IqApiError) as ctx:
            api.close_session("bad")
        self.assertEqual(ctx.exception.status, 404)
        self.assertIn("IQ сесія не знайдена", str(ctx.exception))

    def test_upload_streams_file(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "cap.cu8"
            path.write_bytes(b"\x00\x01" * 100)
            api = iq_api.IqApi(self.base)
            api.upload(path, "cu8", 2_400_000, 1_450_000.0)
            method, url_path, query = _FakeIqHandler.requests_seen[-1]
            self.assertEqual((method, url_path), ("POST", "/api/iq/open"))
            self.assertEqual(query["name"], ["cap.cu8"])
            self.assertEqual(query["format"], ["cu8"])
            self.assertEqual(query["sample_rate"], ["2400000"])
            self.assertEqual(query["center_freq"], ["1450000.000"])

    def test_unified_rows_sync_and_local_delete(self):
        with tempfile.TemporaryDirectory() as tmp:
            client_dir = Path(tmp) / "client"
            server = [
                {"id": "r1", "name": "a.cu8", "file": "a.cu8",
                 "sample_rate": 2_400_000.0, "center_freq": 2_400_000.0,
                 "duration_s": 0.5, "size_bytes": 512.0,
                 "created_at": "2026-12-13T12:30:00+00:00"},
                {"id": "r2", "name": "b.cu8", "file": "b.cu8",
                 "sample_rate": 2_400_000.0, "center_freq": 2_400_000.0,
                 "duration_s": 0.5, "size_bytes": 1024.0,
                 "created_at": "2026-12-13T12:31:00+00:00"},
            ]
            rows = iq_api.build_iq_rows(server, client_dir)
            self.assertEqual(len(rows), 2)
            self.assertTrue(all("on_server" in r and "on_client" in r for r in rows))
            self.assertEqual(iq_api.format_iq_row(rows[0]).split("]")[0], "[сервер")
            api = iq_api.IqApi(self.base)

            result = iq_api.sync_iq_rows(api, rows, ["r1"], client_dir)
            self.assertEqual(result["downloaded"], 1)
            self.assertEqual(result["failed"], 0)
            self.assertTrue((client_dir / "a.cu8").is_file())
            self.assertTrue((client_dir / "r1.json").is_file())

            rows2 = iq_api.build_iq_rows(server, client_dir)
            row1 = next(r for r in rows2 if r["id"] == "r1")
            self.assertTrue(row1["on_server"] and row1["on_client"])
            self.assertIn("[сервер + клієнт]", iq_api.format_iq_row(row1))

            result = iq_api.sync_iq_rows(api, rows2, ["r1"], client_dir)
            self.assertEqual(result["skipped"], 1)

            local_dir = Path(tmp) / "local"
            local_dir.mkdir()
            (local_dir / "loc.cu8").write_bytes(b"\x05" * 64)
            iq_api.write_local_iq_sidecar(local_dir, {
                "id": "loc1", "name": "loc.cu8", "file": "loc.cu8",
                "sample_rate": 240_000.0, "center_freq": 100e6,
                "created_at": "2026-01-01T00:00:00Z", "size_bytes": 64,
            }, "loc.cu8")
            rows3 = iq_api.build_iq_rows([], local_dir)
            self.assertEqual(len(rows3), 1)
            self.assertEqual(iq_api.iq_location_label(rows3[0]), "клієнт")
            result = iq_api.sync_iq_rows(api, rows3, ["loc1"], local_dir)
            self.assertEqual(result["uploaded"], 1)
            self.assertEqual(result["failed"], 0)

            iq_api.delete_local_iq(rows3[0], local_dir)
            self.assertFalse((local_dir / "loc.cu8").exists())
            self.assertFalse((local_dir / "loc1.json").exists())


class LocalIqTests(unittest.TestCase):
    def test_local_iq_engine(self):
        if local_iq is None or getattr(local_iq, "np", None) is None:
            self.skipTest("numpy/local_iq unavailable")
        import numpy as np

        rate = 240_000.0
        count = 24_000  # 0.1 s
        tone_hz = 30_000.0
        n = np.arange(count, dtype=np.float64)
        i = 127.5 + 90.0 * np.cos(2 * np.pi * tone_hz * n / rate)
        q = 127.5 + 90.0 * np.sin(2 * np.pi * tone_hz * n / rate)
        raw = np.empty(count * 2, dtype=np.uint8)
        raw[0::2] = np.clip(np.rint(i), 0, 255).astype(np.uint8)
        raw[1::2] = np.clip(np.rint(q), 0, 255).astype(np.uint8)
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "tone.cu8"
            path.write_bytes(raw.tobytes())
            sess = local_iq.open_local_iq(path, "cu8", rate, 433_920_000.0)
            self.assertEqual(sess.format, "cu8")
            self.assertEqual(sess.kind, "u8")
            self.assertEqual(sess.total_samples, count)
            self.assertAlmostEqual(sess.duration_s, 0.1, places=5)
            info = sess.to_json()
            self.assertEqual(info["center_freq"], 433_920_000.0)
            self.assertTrue(info["iq_id"].startswith("local-"))

            spec = local_iq.spectrum_frame(sess, 0.05, fft=1024, avg=2, flatten=True)
            data = base64.b64decode(spec["data"])
            self.assertEqual(len(data), 1024)
            self.assertGreater(spec["peak_db"], 10.0)
            self.assertAlmostEqual(spec["peak_offset_hz"], tone_hz, delta=2000.0)

            wf = local_iq.waterfall_frame(sess, rows=32, fft=512, avg=2, flatten=True)
            self.assertEqual(wf["rows"], 32)
            self.assertEqual(wf["fft"], 512)
            self.assertEqual(len(base64.b64decode(wf["data"])), 32 * 512)

            audio = local_iq.demod_chunk(sess, 0.0, 0.05, 0.0, "nfm", 12_500.0)
            self.assertGreater(len(audio), 100)
            self.assertEqual(len(audio) % 2, 0)
            scanned = local_iq.scan_file(sess, fft=4096, threshold_db=10.0)
            self.assertIsInstance(scanned.get("signals"), list)

            with self.assertRaises(ValueError):
                local_iq.open_local_iq(Path(tmp) / "missing.cu8", "cu8", rate, 0.0)
            with self.assertRaises(ValueError):
                local_iq.open_local_iq(path, "bogus", rate, 0.0)


class ServerLogicTests(unittest.TestCase):
    def test_build_config_preserves_core_keys_and_validates(self):
        current = {
            "backend": "sdrplay",
            "port": 47391,
            "spectrum_fft": 2048,
            "bandwidth_by_mode": {"wfm": 180000},
            "dsd_channel_map": "test.map",
            "rtl_tcp_exe": "/opt/rtl_tcp",
        }
        config, errors = server_logic.build_config(
            current,
            {
                "host": " 127.0.0.1 ",
                "port": "48000",
                "demo": False,
                "rtl_tcp_port": "1235",
                "rtl_gain": " 28.0 ",
                "multi_overlap_percent": "75",
                "retention_hours": "0",
                "max_record_seconds": "abc",
                "data_dir": " /tmp/data ",
                "iq_recordings_dir": "",
            },
        )
        self.assertEqual(errors, [])
        self.assertEqual(config["host"], "127.0.0.1")
        self.assertEqual(config["port"], 48000)
        self.assertEqual(config["backend"], "sdrplay")
        self.assertEqual(config["spectrum_fft"], 2048)
        self.assertEqual(config["bandwidth_by_mode"], {"wfm": 180000})
        self.assertEqual(config["dsd_channel_map"], "test.map")
        self.assertEqual(config["rtl_tcp_exe"], "/opt/rtl_tcp")
        self.assertEqual(config["rtl_tcp_port"], 1235)
        self.assertEqual(config["rtl_gain"], "28.0")
        self.assertEqual(config["multi_overlap_percent"], 50.0)
        self.assertEqual(config["retention_hours"], 72)
        self.assertEqual(config["max_record_seconds"], 300)
        self.assertEqual(config["data_dir"], "/tmp/data")
        self.assertEqual(config["server_engine"], "rust")
        py_config, _ = server_logic.build_config(
            config, {"port": "47391", "server_engine": "python"}
        )
        self.assertEqual(py_config["server_engine"], "python")
        bad_engine, _ = server_logic.build_config(
            config, {"port": "47391", "server_engine": "unknown"}
        )
        self.assertEqual(bad_engine["server_engine"], "rust")

        demo_config, errors = server_logic.build_config(
            {"backend": "sdrplay"}, {"port": "1", "demo": True}
        )
        self.assertEqual(errors, [])
        self.assertEqual(demo_config["backend"], "mock")
        auto_config, _ = server_logic.build_config(
            demo_config, {"port": "47391", "demo": False}
        )
        self.assertEqual(auto_config["backend"], "auto")

        _, errors = server_logic.build_config(
            {"backend": "auto"}, {"port": "70000", "demo": False}
        )
        self.assertEqual(len(errors), 1)
        self.assertIn("порт", errors[0])

    def test_paths_and_formatting(self):
        with tempfile.TemporaryDirectory() as tmp:
            server_dir = Path(tmp)
            core_dir = server_dir / "core"
            self.assertEqual(
                server_logic.data_dir_for({"data_dir": ""}, server_dir, core_dir),
                (server_dir / "data").resolve(),
            )
            self.assertEqual(
                server_logic.data_dir_for({"data_dir": "custom"}, server_dir, core_dir),
                (core_dir / "custom").resolve(),
            )
            custom = (server_dir / "customdata").resolve()
            self.assertEqual(
                server_logic.profile_path_for({"data_dir": str(custom)}, server_dir, core_dir),
                custom / "profile.json",
            )
        self.assertEqual(server_logic.format_mhz(145_500_000), "145.5000 МГц")
        self.assertEqual(server_logic.format_mhz(0), "-")
        self.assertEqual(server_logic.format_span(2_400_000), "2.40 МГц")
        self.assertEqual(
            server_logic.strip_log_timestamp("2026-12-13 15:12:07,411 INFO app: hello"),
            "INFO app: hello",
        )

    def test_profile_text(self):
        text = server_logic.profile_text(
            {
                "name": "default",
                "entries": [
                    {"kind": "freq", "freq": 112_300_000, "mode": "am", "name": "Tower", "enabled": True},
                    {
                        "kind": "range", "start": 144_000_000, "end": 146_000_000,
                        "step": 12_500, "mode": "nfm", "name": "VHF", "enabled": False,
                    },
                ],
            }
        )
        self.assertIn("Профіль: default   записів: 2", text)
        self.assertIn("✓  112.3000 МГц  AM  Tower", text)
        self.assertIn("✗  144.0000-146.0000 МГц, крок 12.5 кГц  NFM  VHF", text)

    def test_device_rows_and_summary(self):
        root = {
            "device": {"driver": "multi"},
            "multi": True,
            "devices": [
                {"name": "RTL-SDR #0", "id": "rtl0", "driver": "rtltcp", "role": "active",
                 "connected": True, "center_hz": 1_000_000_000, "span_hz": 2_160_000},
                {"name": "RSP1", "id": "sdrplay:1", "driver": "sdrplay", "role": "panorama",
                 "connected": False, "error": "API not running"},
            ],
        }
        rows = server_logic.device_rows(root)
        self.assertEqual(len(rows), 2)
        self.assertEqual(rows[0]["status"], "Активний")
        self.assertEqual(rows[0]["center"], "1000.0000 МГц")
        self.assertEqual(rows[0]["span"], "2.16 МГц")
        self.assertEqual(rows[1]["status"], "Очікування / помилка")
        self.assertEqual(rows[1]["error"], "API not running")
        roles_root = {
            "device": {"driver": "multi"},
            "multi": True,
            "devices": [
                {"name": "Fobos", "id": "fobos1", "driver": "fobos",
                 "work_role": "spectrum", "activity": "spectrum", "connected": True,
                 "desired_rate": 16_000_000, "center_hz": 103_900_000, "span_hz": 16_000_000},
                {"name": "RTL", "id": "rtl0", "driver": "rtltcp",
                 "work_role": "scan", "activity": "scanning", "connected": True,
                 "desired_rate": 2_400_000, "center_hz": 124_000_000, "span_hz": 2_400_000},
            ],
        }
        role_rows = server_logic.device_rows(roles_root)
        self.assertEqual(role_rows[0]["status"], "Спектр")
        self.assertIn("Тримає панораму", role_rows[0]["usage"])
        self.assertIn("Fs 16", role_rows[0]["usage"])
        self.assertEqual(role_rows[1]["status"], "Сканер")
        self.assertIn("Сканує частоти", role_rows[1]["usage"])
        self.assertEqual(role_rows[1]["center"], "124.0000 МГц")
        summary = server_logic.discovery_summary(root, rows, True)
        self.assertIn("знайдено 2", summary)
        self.assertIn("очікування 1", summary)
        mock_root = {"device": {"driver": "mock"}, "devices": [{"id": "mock", "driver": "mock"}]}
        mock_rows = server_logic.device_rows(mock_root)
        self.assertEqual(mock_rows[0]["status"], "Демо")
        self.assertIn("Демо-режим", server_logic.discovery_summary(mock_root, mock_rows, True))
        self.assertIn("зупинено", server_logic.discovery_summary({}, [], False))


class FobosTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        if str(ROOT / "server" / "core") not in sys.path:
            sys.path.insert(0, str(ROOT / "server" / "core"))
        from app.tuners import fobos, multi
        import span_menu
        cls.fobos = fobos
        cls.multi = multi
        cls.span_menu = span_menu

    def test_rate_normalization_rev3_and_rev4(self):
        dev = self.fobos.FobosDevice(sample_rate=2_400_000)
        self.assertEqual(dev.normalize_sample_rate(8_000_000), 8_000_000)
        self.assertEqual(dev.normalize_sample_rate(9_000_000), 8_000_000)
        self.assertEqual(dev.normalize_sample_rate(120_000_000), 50_000_000)
        dev._limits = self.fobos._LIMITS[4]
        self.assertEqual(dev.normalize_sample_rate(61_000_000), 61_000_000)
        self.assertEqual(dev.normalize_sample_rate(100_000_000), 64_000_000)

    def test_gain_mapping_uses_lna_and_vga_steps(self):
        dev = self.fobos.FobosDevice()
        self.assertEqual(dev._gain_codes(None), (3, 8))
        self.assertEqual(dev._gain_codes(0.0), (0, 0))
        self.assertEqual(dev._gain_codes(16.0), (2, 0))
        self.assertEqual(dev._gain_codes(33.0), (3, 0))
        self.assertEqual(dev._gain_codes(50.0), (3, 8))
        self.assertEqual(dev._gain_codes(100.0), (3, 8))

    def test_raw_conversion_flags_and_dc(self):
        fobos = self.fobos
        n = fobos._PACK_SAMPLES
        raw = [[int(fobos._ADC_MIDSCALE) + 10, int(fobos._ADC_MIDSCALE) - 10]] * n
        # Set the IQ flag in the first two words: I comes from word 0.
        raw[0][0] |= fobos._USB_FLAG_IQ
        raw[0][1] |= fobos._USB_FLAG_IQ
        buf = bytearray()
        for a, b in raw:
            buf += struct.pack("<HH", a, b)
        iq = fobos._convert_raw_iq(bytes(buf), dc_remove=False)
        self.assertEqual(len(iq), n)
        self.assertAlmostEqual(float(iq[1].real), 10.0 / 8192.0, places=5)
        self.assertAlmostEqual(float(iq[1].imag), -10.0 / 8192.0, places=5)
        iq_dc = fobos._convert_raw_iq(bytes(buf), dc_remove=True)
        self.assertLess(abs(complex(iq_dc.mean())), 1e-5)

        # Two packs with the ORDER flag: the pair is delivered swapped.
        words = []
        for pack_value in (1000, 2000):
            for idx in range(n):
                words.append([int(fobos._ADC_MIDSCALE) + pack_value, int(fobos._ADC_MIDSCALE)])
        # Put the order/iq flags into both first words of the first pack only
        # (the flag intersection is read from the very first sample pair).
        words[0][0] |= fobos._USB_FLAG_IQ | fobos._USB_FLAG_ORDER
        words[0][1] |= fobos._USB_FLAG_IQ | fobos._USB_FLAG_ORDER
        buf = b"".join(struct.pack("<HH", a, b) for a, b in words)
        iq = fobos._convert_raw_iq(buf, dc_remove=False)
        # Second-first order: output pack 0 came from source pack 1 (2000).
        self.assertAlmostEqual(float(iq[2].real), 2000.0 / 8192.0, places=4)
        self.assertAlmostEqual(float(iq[n].real), 1000.0 / 8192.0, places=4)

    def test_fast_decimator_offset_tone_and_alias_rejection(self):
        import numpy as np
        from app.tuners import rtltcp

        sr = 8_000_000
        dev = rtltcp.RtltcpDevice("127.0.0.1", 1, sample_rate=sr)
        dev.sample_rate = sr
        dev.info.sample_rate = sr
        n = 200_000
        t = np.arange(n, dtype=np.float64)
        offset = 2_000_000.0
        work_rate = 320_000.0
        dev.set_offset(offset)
        desired = 0.2 * np.exp(2j * np.pi * offset * t / sr)
        iq = desired.astype(np.complex64)
        out, wr = dev._downconvert_decimate(iq, sr)
        self.assertAlmostEqual(wr, work_rate, delta=1000.0)
        # The selected tone lands at DC with its original amplitude.
        dc = abs(complex(np.mean(out[500:])))
        self.assertAlmostEqual(dc, 0.2, delta=0.02)

        # A strong tone one output-bandwidth away would alias onto DC; the
        # complex decimation filter must reject it.
        dev.set_offset(offset)
        alias = 0.2 * np.exp(2j * np.pi * (offset + work_rate) * t / sr)
        out_alias, _ = dev._downconvert_decimate(alias.astype(np.complex64), sr)
        leak = float(np.sqrt(np.mean(np.abs(out_alias[500:]) ** 2)))
        self.assertLess(leak, dc * 0.01)

    def test_scale_hooks_match_normalized_iq(self):
        import numpy as np
        from app.tuners import rtltcp

        rng = np.random.default_rng(7)
        n = 200_000
        iq = (rng.standard_normal(n) + 1j * rng.standard_normal(n)).astype(np.complex64)
        iq *= 0.05
        dev_norm = rtltcp.RtltcpDevice("127.0.0.1", 1, sample_rate=8_000_000)
        dev_norm.sample_rate = 8_000_000
        dev_norm.info.sample_rate = 8_000_000
        dev_scaled = self.fobos.FobosDevice(sample_rate=8_000_000)
        dev_scaled.sample_rate = 8_000_000
        dev_scaled.info.sample_rate = 8_000_000
        y_norm, wr_norm = dev_norm._downconvert_decimate(iq, 8_000_000)
        scale = self.fobos._ADC_MIDSCALE
        y_scaled, wr_scaled = dev_scaled._downconvert_decimate(
            (iq * np.float32(scale)), 8_000_000
        )
        self.assertAlmostEqual(wr_norm, wr_scaled)
        self.assertEqual(len(y_norm), len(y_scaled))
        self.assertLess(float(np.max(np.abs(y_norm - y_scaled))), 1e-3)
        # Spectrum PSD/noise must be independent of the deferred input scale.
        spec_n, noise_n, psd_n = dev_norm._spectrum(iq)
        spec_s, noise_s, psd_s = dev_scaled._spectrum(iq * np.float32(scale))
        self.assertEqual(len(spec_n), len(spec_s))
        self.assertAlmostEqual(float(noise_n), float(noise_s), delta=0.1)
        self.assertLess(float(np.max(np.abs(psd_n - psd_s))), 0.1)

    def test_waterfall_cadence_constant_across_rates(self):
        for rate in (8_000_000, 10_000_000, 12_500_000, 16_000_000, 20_000_000,
                     25_000_000, 32_000_000, 40_000_000, 50_000_000):
            dev = self.fobos.FobosDevice(sample_rate=rate)
            self.assertEqual(dev._spectrum_emit_every, 5)
            frame = dev._chunk_samples / float(rate) * dev._spectrum_emit_every
            self.assertGreater(frame, 0.060)
            self.assertLess(frame, 0.072)

    def test_multi_device_role_partition_and_panorama_frame(self):
        import numpy as np
        from app.tuners.mock import MockDevice

        a, b = MockDevice("dev-a"), MockDevice("dev-b")
        md = self.multi.MultiDevice([a, b])
        a.info.driver = "fobos"
        a.sample_rate = 8_000_000
        a.info.sample_rate = 8_000_000
        b.info.driver = "rtltcp"
        b.sample_rate = 2_400_000
        b.info.sample_rate = 2_400_000
        md.slots[0].role = "spectrum"
        md.slots[1].role = "scan"
        for slot in md.slots:
            slot.connected = True
        self.assertEqual([s.device.info.id for s in md._pano_slots(True)], ["dev-a"])
        self.assertEqual([s.device.info.id for s in md._scan_slots(True)], ["dev-b"])
        md.set_scanning(True)
        md._scan_active = md.slots[1]
        self.assertTrue(md.spectrum_source_separate())
        md._opened = True
        md._center = 103_900_000
        md._user_offset = 0.0
        md._mode = "wfm"
        md._half_span = 4_000_000.0
        md.slots[0].span_hz = 8_000_000.0
        md.slots[0].usable_hz = 7_360_000.0
        md.slots[1].span_hz = 2_400_000.0
        md.slots[1].usable_hz = 2_160_000.0
        md.slots[0].psd_db = np.zeros(64, dtype=np.float32)
        md.slots[1].psd_db = np.zeros(64, dtype=np.float32)
        import time as _time
        md.slots[0].psd_time = _time.monotonic()
        md.slots[1].psd_time = _time.monotonic()
        frame = md.panorama_frame()
        self.assertIsNotNone(frame)
        self.assertEqual(frame["bins"], len(frame["data"]))
        self.assertEqual(frame["freq"], 103_900_000)
        self.assertEqual(frame["mode"], "wfm")
        self.assertAlmostEqual(frame["span_hz"], 8_000_000.0, places=0)
        md.set_scanning(False)
        self.assertFalse(md.spectrum_source_separate())

    def test_multi_compute_modes_and_listen_stream(self):
        import asyncio
        from app.tuners.base import AudioChunk
        from app.tuners.mock import MockDevice

        a, b, c = MockDevice("dev-a"), MockDevice("dev-b"), MockDevice("dev-c")
        md = self.multi.MultiDevice([a, b, c])
        md.slots[0].role = "spectrum"
        md.slots[1].role = "scan"
        md.slots[2].role = "both"
        for slot in md.slots:
            slot.connected = True
        md._opened = True
        md._active = md.slots[0]
        md._user_offset = 0.0
        md._center = 103_900_000
        # Listening: active receiver is full, other panorama slice only PSD,
        # idle scan receiver is skipped completely.
        self.assertEqual(md._slot_compute_mode(md.slots[0]), "full")
        self.assertEqual(md._slot_compute_mode(md.slots[2]), "spectrum")
        self.assertEqual(md._slot_compute_mode(md.slots[1]), "skip")
        self.assertFalse(md.listen_stream_separate())
        # Scanning on the scan role while a separate panorama receiver keeps
        # the VFO listening stream alive.
        md.set_scanning(True)
        self.assertEqual(md._scan_active, md.slots[1])
        self.assertIs(md._active, md.slots[0])
        self.assertTrue(md.spectrum_source_separate())
        self.assertTrue(md.listen_stream_separate())
        self.assertEqual(md._slot_compute_mode(md.slots[0]), "full")
        self.assertEqual(md._slot_compute_mode(md.slots[1]), "full")
        self.assertEqual(md._slot_compute_mode(md.slots[2]), "spectrum")
        chunk = AudioChunk(pcm=b"\x01\x00\x02\x00", rssi=-25.0, ts=1.0)
        md._enqueue(md.slots[0].queue, chunk)
        got = asyncio.run(md.listen_read())
        self.assertIs(got, chunk)
        md.set_scanning(False)
        self.assertFalse(md.listen_stream_separate())
        self.assertIsNone(asyncio.run(md.listen_read()))
        self.assertEqual(md._slot_compute_mode(md.slots[1]), "skip")

    def test_compute_mode_spectrum_only_and_skip(self):
        import numpy as np
        dev = self.fobos.FobosDevice(sample_rate=8_000_000)
        dev._mode = "wfm"
        dev.bandwidth_hz = 200_000
        iq = (0.2 * np.exp(1j * 0.01 * np.arange(8192))).astype(np.complex64)
        dev.set_compute_mode("spectrum")
        chunk = dev._demod_iq(iq)
        self.assertEqual(chunk.pcm, b"")
        self.assertIsNotNone(chunk.psd_db)
        self.assertTrue(chunk.spectrum)
        self.assertEqual(dev._compute_mode, "spectrum")
        dev.set_compute_mode("full")
        chunk = dev._demod_iq(iq)
        self.assertGreater(len(chunk.pcm), 0)

    def test_scan_shard_allocation_ranges_and_frequencies(self):
        from app.scan import _allocate_scan_shards
        r1 = [(100_000_000 + i * 125_000, "wfm", "FM") for i in range(10)]
        r2 = [(433_000_000 + i * 25_000, "nfm", "PMR") for i in range(4)]
        freqs = [([(112_300_000 + i * 1_000_000, "am", f"f{i}")],) for i in range(8)]
        fg = [f[0] for f in freqs]
        # One range -> one dongle, free dongles split the frequencies.
        shards = _allocate_scan_shards([r1], fg, 3)
        self.assertEqual(shards[0], r1)
        self.assertFalse(any(i[0] in [x[0] for x in r1] for i in (shards[1] + shards[2])))
        self.assertEqual(len(shards[1]) + len(shards[2]), 8)
        self.assertEqual(len(shards[1]), 4)
        self.assertEqual(len(shards[2]), 4)
        # Two ranges -> each dedicated dongle; only the third free dongle
        # receives (all) discrete frequencies.
        shards = _allocate_scan_shards([r1, r2], fg, 3)
        self.assertEqual(shards[0], r1)
        self.assertEqual(shards[1], r2)
        self.assertEqual(len(shards[2]), 8)
        # One range alone -> only one dongle works, others stay idle.
        shards = _allocate_scan_shards([r1], [], 3)
        self.assertEqual(shards[0], r1)
        self.assertEqual(shards[1], [])
        self.assertEqual(shards[2], [])
        # Only frequencies -> distributed among all scanner dongles.
        shards = _allocate_scan_shards([], fg, 3)
        self.assertEqual([len(x) for x in shards], [3, 3, 2])
        # More ranges than dongles -> balanced, frequencies still not lost.
        shards = _allocate_scan_shards([r1, r2, r1], fg, 2)
        self.assertEqual(len(shards[0]) + len(shards[1]), 24 + 8)

    def test_multi_extra_scan_views_and_plan_override(self):
        import asyncio
        from app.tuners.mock import MockDevice
        from app.scan import ScanEngine

        a, b, c = MockDevice("scan-a"), MockDevice("scan-b"), MockDevice("pano")
        md = self.multi.MultiDevice([a, b, c])
        md.slots[0].role = "scan"
        md.slots[1].role = "scan"
        md.slots[2].role = "spectrum"
        for slot in md.slots:
            slot.connected = True
        md._opened = True
        md._active = md.slots[2]
        md._center = 100_000_000
        md.set_scanning(True)
        self.assertIs(md._scan_active, md.slots[0])
        views = md.extra_scan_views()
        self.assertEqual(len(views), 1)
        self.assertIs(views[0]._slot, md.slots[1])
        md.register_extra_scan_slot(md.slots[1], True)
        self.assertEqual(md._slot_compute_mode(md.slots[0]), "full")
        self.assertEqual(md._slot_compute_mode(md.slots[1]), "full")
        described = {d["id"]: d for d in md.describe_devices()}
        self.assertTrue(described["scan-a"]["scan_active"])
        self.assertTrue(described["scan-b"]["scan_active"])
        self.assertFalse(described["pano"]["scan_active"])
        md.register_extra_scan_slot(md.slots[1], False)
        self.assertEqual(md._slot_compute_mode(md.slots[1]), "skip")
        md.set_scanning(False)
        self.assertEqual(md.extra_scan_views(), [])
        # Worker engines use a plan override without touching the profile.
        from app.models import ScanProfile
        engine = object.__new__(ScanEngine)
        engine._plan_override = [(100_000_000, "nfm", "x")]
        engine.profile = ScanProfile()
        self.assertEqual(engine._build_plan(), [(100_000_000, "nfm", "x")])

    def test_scan_panorama_pacing_decoupled(self):
        import asyncio
        import time
        from app.models import ScanProfile
        from app.scan import ScanEngine
        from app.tuners.base import AudioChunk

        class FakeDev:
            def panorama_frame(self):
                return {
                    "data": b"\x00" * 16, "bins": 16, "span_hz": 8e6,
                    "freq": 103_900_000, "tuned": 103_900_000,
                    "offset": 0.0, "mode": "wfm",
                }

            def spectrum_source_separate(self):
                return True

        engine = object.__new__(ScanEngine)
        engine.device = FakeDev()
        engine.current_mode = "wfm"
        engine.profile = ScanProfile()
        engine._stop = asyncio.Event()
        engine._last_pano_emit = 0.0
        engine.spectrum_fps = "auto"
        engine._pano_loop_active = True
        frames: list[float] = []

        async def publish(payload):
            frames.append(time.monotonic())

        engine.publish_json = publish
        self.assertAlmostEqual(engine._panorama_interval(), 0.066, places=3)
        engine.spectrum_fps = "15"
        self.assertAlmostEqual(engine._panorama_interval(), 1 / 15 - 0.004, places=3)
        engine.spectrum_fps = "30"
        self.assertAlmostEqual(engine._panorama_interval(), 1 / 30 - 0.004, places=3)
        engine.spectrum_fps = "auto"

        async def run():
            task = asyncio.create_task(engine._forward_separate_panorama())
            await asyncio.sleep(0.29)
            engine._stop.set()
            task.cancel()
            try:
                await task
            except asyncio.CancelledError:
                pass
            # The scan loop must not double-publish while the steady task owns
            # the separate panorama.
            before = len(frames)
            await engine._emit_spectrum(AudioChunk(pcm=b"\x00\x00", rssi=-30.0, ts=0.0))
            self.assertEqual(len(frames), before)

        asyncio.run(run())
        self.assertGreaterEqual(len(frames), 4)
        gaps = [b - a for a, b in zip(frames, frames[1:])]
        self.assertLess(max(gaps), 0.12)

    def test_spectrum_fps_pacing(self):
        dev = self.fobos.FobosDevice(sample_rate=8_000_000)
        self.assertEqual(dev._spectrum_emit_every, 5)
        self.assertEqual(getattr(dev, "_spectrum_min_interval", 0.0), 0.0)
        self.assertTrue(dev.set_spectrum_fps("15"))
        self.assertEqual(dev._spectrum_emit_every, 1)
        self.assertAlmostEqual(dev._spectrum_min_interval, 1.0 / 15.0 - 0.006)
        self.assertTrue(dev.set_spectrum_fps("auto"))
        self.assertEqual(dev._spectrum_emit_every, 5)
        self.assertEqual(dev._spectrum_min_interval, 0.0)

    def test_parser_span_options_for_fobos(self):
        rates = [r["hz"] for r in self.span_menu._rate_options(50_000_000, "fobos")]
        self.assertEqual(
            rates,
            [8_000_000, 10_000_000, 12_500_000, 16_000_000, 20_000_000,
             25_000_000, 32_000_000, 40_000_000, 50_000_000],
        )
        rates64 = [r["hz"] for r in self.span_menu._rate_options(64_000_000, "fobos")]
        self.assertEqual(rates64[-1], 64_000_000)

    def test_multi_rate_target_and_server_config_fields(self):
        dev = self.fobos.FobosDevice(sample_rate=8_000_000)
        self.assertEqual(self.multi._device_rate_target(dev, 2_400_000), 8_000_000)
        self.assertEqual(self.multi._device_rate_target(dev, 12_500_000), 12_500_000)
        self.assertEqual(self.multi._device_rate_target(dev, 60_000_000), 50_000_000)
        multi = self.multi.MultiDevice([dev])
        multi.slots[0].connected = True
        self.assertEqual(multi.sample_rate_limit(), 50_000_000)
        cfg, errors = server_logic.build_config(
            {}, {"port": "47391", "fobos_serial": "ABC123", "fobos_sample_rate": "16000000"}
        )
        self.assertEqual(errors, [])
        self.assertEqual(cfg["fobos_serial"], "ABC123")
        self.assertEqual(cfg["fobos_sample_rate"], 16_000_000)
        cfg, _ = server_logic.build_config({}, {"fobos_sample_rate": "1"})
        self.assertEqual(cfg["fobos_sample_rate"], 8_000_000)


class HackrfTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        if str(ROOT / "server" / "core") not in sys.path:
            sys.path.insert(0, str(ROOT / "server" / "core"))
        from app.tuners import hackrf, multi
        import span_menu
        cls.hackrf = hackrf
        cls.multi = multi
        cls.span_menu = span_menu

    def test_limits_and_rate_normalization(self):
        dev = self.hackrf.HackrfDevice(sample_rate=8_000_000)
        self.assertEqual(dev.info.driver, "hackrf")
        self.assertEqual(dev.info.min_freq, 1_000_000)
        self.assertEqual(dev.info.max_freq, 6_000_000_000)
        self.assertEqual(dev.info.max_sample_rate, 20_000_000)
        self.assertEqual(dev.normalize_sample_rate(1_000_000), 2_000_000)
        self.assertEqual(dev.normalize_sample_rate(8_000_000), 8_000_000)
        self.assertEqual(dev.normalize_sample_rate(12_500_000), 12_500_000)
        self.assertEqual(dev.normalize_sample_rate(40_000_000), 20_000_000)

    def test_gain_mapping(self):
        dev = self.hackrf.HackrfDevice()
        self.assertEqual(dev._gain_values(None), (24, 24, 0))
        self.assertEqual(dev._gain_values(0.0), (0, 0, 0))
        self.assertEqual(dev._gain_values(24.0), (24, 0, 0))
        self.assertEqual(dev._gain_values(30.0), (24, 6, 0))
        self.assertEqual(dev._gain_values(50.0), (40, 10, 0))

    def test_raw_iq_and_cu8_conversion(self):
        raw = struct.pack("<bbbb", 127, -128, 0, 64)
        iq = self.hackrf.HackrfDevice._raw_to_iq(raw)
        self.assertEqual(len(iq), 2)
        self.assertAlmostEqual(float(iq[0].real), 127.0 / 128.0, places=5)
        self.assertAlmostEqual(float(iq[0].imag), -1.0, places=5)
        self.assertAlmostEqual(float(iq[1].real), 0.0, places=5)
        self.assertAlmostEqual(float(iq[1].imag), 0.5, places=5)
        cu8 = self.hackrf.HackrfDevice._signed_to_cu8(raw)
        self.assertEqual(cu8, bytes((0xFF, 0x00, 0x80, 0xC0)))

    def test_dc_offset_removed_from_spectrum_centre(self):
        import numpy as np
        dev = self.hackrf.HackrfDevice(sample_rate=20_000_000)
        rng = np.random.default_rng(3)
        n = 40_000
        noise = (rng.standard_normal(n) + 1j * rng.standard_normal(n)).astype(np.complex64) * 0.02
        # Strong stationary DC plus a drifting per-segment offset, like the
        # HackRF zero-IF leakage that used to paint a white stripe.
        dc = 0.25 - 0.18j
        drift = (0.005 * np.sin(np.arange(n) / 1500.0)).astype(np.float32)
        iq = noise + np.complex64(dc) + drift
        cleared = iq - np.complex64(iq.mean())
        pano, _, _ = dev._spectrum(cleared)
        bins = np.frombuffer(pano, dtype=np.uint8)
        center = bins[len(bins) // 2 - 1: len(bins) // 2 + 2]
        median = float(np.median(bins))
        self.assertLess(float(np.max(center)), median + 12.0)
        self.assertGreater(float(np.min(center)), median - 12.0)

    def test_chunk_cadence_across_rates(self):
        for rate in (2_000_000, 4_000_000, 8_000_000, 10_000_000, 12_500_000,
                     16_000_000, 20_000_000):
            dev = self.hackrf.HackrfDevice(sample_rate=rate)
            self.assertEqual(dev._chunk_bytes, dev._chunk_samples * 2)
            chunk_s = dev._chunk_samples / float(rate)
            self.assertGreater(chunk_s, 0.014)
            self.assertLess(chunk_s, 0.018)
            # Wall-clock gate keeps ~64 ms between waterfall rows; the
            # 16 ms chunk grid makes the actual emit cadence 56..72 ms.
            self.assertEqual(dev._spectrum_emit_every, 1)
            self.assertAlmostEqual(dev._spectrum_min_interval, 0.056)
            self.assertGreater(dev._spectrum_min_interval + chunk_s, 0.068)
            self.assertLess(dev._spectrum_min_interval + 2 * chunk_s, 0.090)

    def test_multi_rate_target_and_choices(self):
        dev = self.hackrf.HackrfDevice(sample_rate=8_000_000)
        self.assertEqual(self.multi._device_rate_target(dev, 1_000_000), 2_000_000)
        self.assertEqual(self.multi._device_rate_target(dev, 12_500_000), 12_500_000)
        self.assertEqual(self.multi._device_rate_target(dev, 40_000_000), 20_000_000)
        multi = self.multi.MultiDevice([dev])
        multi.slots[0].connected = True
        self.assertEqual(multi.sample_rate_limit(), 20_000_000)
        choices = self.multi._device_rate_choices(dev)
        self.assertEqual(
            choices,
            [2_000_000, 4_000_000, 8_000_000, 10_000_000, 12_500_000, 16_000_000, 20_000_000],
        )

    def test_parser_span_options_for_hackrf(self):
        rates = [r["hz"] for r in self.span_menu._rate_options(20_000_000, "hackrf")]
        self.assertEqual(
            rates,
            [2_000_000, 4_000_000, 8_000_000, 10_000_000, 12_500_000, 16_000_000, 20_000_000],
        )

    def test_spectrum_fps_pacing(self):
        dev = self.hackrf.HackrfDevice(sample_rate=20_000_000)
        self.assertEqual(dev._spectrum_min_interval, self.hackrf._SPECTRUM_MIN_INTERVAL)
        self.assertTrue(dev.set_spectrum_fps("auto"))
        self.assertEqual(dev._spectrum_min_interval, self.hackrf._SPECTRUM_MIN_INTERVAL)
        self.assertTrue(dev.set_spectrum_fps("15"))
        self.assertAlmostEqual(dev._spectrum_min_interval, 1.0 / 15.0 - 0.006)
        self.assertTrue(dev.set_spectrum_fps("30"))
        self.assertAlmostEqual(dev._spectrum_min_interval, 1.0 / 30.0 - 0.006)
        self.assertFalse(dev.set_spectrum_fps("bad"))
        self.assertTrue(dev.set_spectrum_fps("0"))
        self.assertEqual(dev._spectrum_min_interval, self.hackrf._SPECTRUM_MIN_INTERVAL)
        cfg = self.hackrf.config if hasattr(self.hackrf, "config") else None
        if cfg is not None:
            self.assertEqual(cfg.normalize_spectrum_fps("auto"), "auto")
            self.assertEqual(cfg.normalize_spectrum_fps("15"), "15")
            self.assertEqual(cfg.normalize_spectrum_fps(30), "30")
            self.assertEqual(cfg.normalize_spectrum_fps("25"), "auto")
            self.assertEqual(cfg.normalize_spectrum_fps("junk"), "auto")

    def test_server_config_fields(self):
        cfg, errors = server_logic.build_config(
            {}, {"port": "47391", "hackrf_serial": "ABC123", "hackrf_sample_rate": "16000000"}
        )
        self.assertEqual(errors, [])
        self.assertEqual(cfg["hackrf_serial"], "ABC123")
        self.assertEqual(cfg["hackrf_sample_rate"], 16_000_000)
        cfg, _ = server_logic.build_config({}, {"hackrf_sample_rate": "1"})
        self.assertEqual(cfg["hackrf_sample_rate"], 8_000_000)


class ChannelFilterTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        if str(ROOT / "server" / "core") not in sys.path:
            sys.path.insert(0, str(ROOT / "server" / "core"))
        from app import config
        from app.tuners import rtltcp
        cls.config = config
        cls.rtltcp = rtltcp

    def _device(self, mode="wfm", bandwidth=200_000, rate=400_000):
        dev = self.rtltcp.RtltcpDevice("127.0.0.1", 1, sample_rate=rate)
        dev.sample_rate = rate
        dev.info.sample_rate = rate
        dev._mode = mode
        dev.bandwidth_hz = bandwidth
        return dev

    def test_config_normalization(self):
        c = self.config
        self.assertEqual(c.normalize_filter_window("blackman-harris-4"), "blackman-harris-4")
        self.assertEqual(c.normalize_filter_window("BH4"), "blackman-harris-4")
        self.assertEqual(c.normalize_filter_window("hamming"), "hamming")
        self.assertEqual(c.normalize_filter_window("junk"), "blackman-harris-4")
        self.assertEqual(c.normalize_filter_order("auto"), 0)
        self.assertEqual(c.normalize_filter_order("250"), 250)
        self.assertEqual(c.normalize_filter_order("1000"), 1000)
        self.assertEqual(c.normalize_filter_order("7"), 0)

    def test_auto_order_matches_sdrsharp(self):
        dev = self._device("wfm", 200_000)
        self.assertEqual(dev._effective_filter_order(), 250)
        self.assertEqual(len(dev._filter_taps(100_000, 400_000)), 250)
        dev._mode = "nfm"
        dev.bandwidth_hz = 12_500
        self.assertEqual(dev._effective_filter_order(), 1000)
        self.assertEqual(len(dev._filter_taps(6_250, 400_000)), 1000)
        self.assertTrue(dev.set_channel_filter(order=500))
        self.assertEqual(dev._effective_filter_order(), 500)
        self.assertEqual(len(dev._filter_taps(6_250, 400_000)), 500)
        self.assertTrue(dev.set_channel_filter(order=0))
        self.assertEqual(dev._effective_filter_order(), 1000)

    def test_blackman_harris_rejects_adjacent_channel(self):
        import numpy as np
        dev = self._device("wfm", 200_000)
        fc = 100_000.0
        rate = 400_000.0
        dev.set_channel_filter(window="hamming", order=250)
        hamming = dev._filter_taps(fc, rate)
        dev.set_channel_filter(window="blackman-harris-4", order=250)
        bh4 = dev._filter_taps(fc, rate)
        self.assertEqual(len(hamming), len(bh4))
        freqs = np.fft.rfftfreq(8192, d=1.0 / rate)
        db_h = 20 * np.log10(np.abs(np.fft.rfft(hamming, 8192)) + 1e-9)
        db_b = 20 * np.log10(np.abs(np.fft.rfft(bh4, 8192)) + 1e-9)
        # Stopband begins at ~125 kHz; BH4 should be far cleaner than Hamming.
        stop = freqs >= 125_000
        self.assertLess(float(np.max(db_b[stop])), float(np.max(db_h[stop])) - 15.0)
        self.assertLess(float(np.max(db_b[stop])), -80.0)
        # Pass-band near 30 kHz is essentially flat.
        self.assertAlmostEqual(float(db_b[np.argmin(np.abs(freqs - 30_000))]), 0.0, delta=0.5)

    def test_audio_lowpass_removes_alias_band(self):
        import numpy as np
        dev = self._device("wfm", 200_000)
        rate = 400_000.0
        n = 32_000
        t = np.arange(n, dtype=np.float64) / rate
        low = np.sin(2 * np.pi * 1_000.0 * t).astype(np.float32)
        high = np.sin(2 * np.pi * 10_000.0 * t).astype(np.float32)
        dev._audio_tail = np.zeros(0, dtype=np.float32)
        out_low = dev._filter_audio_lowpass(low, rate)
        dev._audio_tail = np.zeros(0, dtype=np.float32)
        out_high = dev._filter_audio_lowpass(high, rate)
        rms_low = float(np.sqrt(np.mean(out_low[4000:] ** 2)))
        rms_high = float(np.sqrt(np.mean(out_high[4000:] ** 2)))
        self.assertGreater(rms_low, 0.5)
        self.assertLess(rms_high, rms_low * 0.05)
        dev.set_channel_filter(audio=False)
        self.assertFalse(dev.filter_audio)
        self.assertIs(dev._filter_audio_lowpass(high, rate), high)


class SdrplayYieldTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        if str(ROOT / "server" / "core") not in sys.path:
            sys.path.insert(0, str(ROOT / "server" / "core"))

    def test_buffered_iq_block_yields_event_loop(self):
        import asyncio
        from app.tuners.sdrplay import SdrplayDevice

        dev = SdrplayDevice(sample_rate=2_400_000)
        block = dev._block_samples
        dev._cb_i = bytearray(block * 4)
        dev._cb_q = bytearray(block * 4)
        dev._cb_samples = block * 2
        dev._initialised = True
        dev._cb_event = asyncio.Event()

        async def run():
            started = []

            async def other():
                started.append(True)

            task = asyncio.create_task(other())
            ib, qb = await dev._take_iq_block()
            ran_before_return = bool(started)
            await task
            return ran_before_return, len(ib), len(qb)

        ran, lib, lqb = asyncio.run(run())
        self.assertTrue(ran, "buffered SDRplay read must yield to the event loop")
        self.assertEqual(lib, block * 2)
        self.assertEqual(lqb, block * 2)

    def test_rtltcp_open_cancel_releases_connection(self):
        import asyncio
        from app.tuners.rtltcp import RtltcpDevice

        async def run():
            async def handler(reader, writer):
                try:
                    await reader.read(64)
                except Exception:
                    pass
                finally:
                    writer.close()

            server = await asyncio.start_server(handler, "127.0.0.1", 0)
            port = server.sockets[0].getsockname()[1]
            dev = RtltcpDevice("127.0.0.1", port, sample_rate=2_400_000)
            task = asyncio.create_task(dev.open())
            await asyncio.sleep(0.08)
            task.cancel()
            with self.assertRaises(asyncio.CancelledError):
                await task
            server.close()
            await server.wait_closed()
            return dev._writer, dev._reader, dev.info.connected

        writer, reader, connected = asyncio.run(run())
        self.assertIsNone(writer)
        self.assertIsNone(reader)
        self.assertFalse(connected)


class SpanMenuRoleTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        if str(ROOT / "client" / "linux" / "sdrscan_gtk") not in sys.path:
            sys.path.insert(0, str(ROOT / "client" / "linux" / "sdrscan_gtk"))
        import span_menu

        cls.span_menu = span_menu

    @staticmethod
    def _devices():
        return [
            {"id": "fobos", "driver": "fobos", "connected": True, "work_role": "spectrum",
             "sample_rate": 10_000_000, "max_sample_rate": 50_000_000},
            {"id": "rtl", "driver": "rtltcp", "connected": True, "work_role": "scan",
             "sample_rate": 3_200_000, "max_sample_rate": 3_200_000},
            {"id": "hackrf", "driver": "hackrf", "connected": True, "work_role": "scan",
             "sample_rate": 8_000_000, "max_sample_rate": 20_000_000},
            {"id": "sdrplay", "driver": "sdrplay", "connected": True, "work_role": "scan",
             "sample_rate": 3_200_000, "max_sample_rate": 3_200_000},
        ]

    def test_single_spectrum_receiver_gets_own_rate_menu(self):
        menu = self.span_menu.build_span_options(
            driver="multi", devices=self._devices(), sample_rate=10_000_000,
            span_choices=[], current_span=10_000_000,
        )
        hz = [item["hz"] for item in menu["options"]]
        self.assertEqual(hz[:3], [8_000_000, 10_000_000, 12_500_000])
        self.assertIn(50_000_000, hz)
        self.assertEqual(menu["selected"], 1)
        self.assertTrue(all(item["kind"] == "rate" for item in menu["options"]))
        self.assertFalse(any("мульти" in item["label"] for item in menu["options"]))

    def test_two_spectrum_receivers_use_multi_overlap_menu(self):
        devices = self._devices()
        devices[1]["work_role"] = "spectrum"
        choices = [
            {"percent": 0.0, "span_hz": 13_200_000},
            {"percent": 25.0, "span_hz": 12_775_000},
            {"percent": 50.0, "span_hz": 12_350_000},
        ]
        menu = self.span_menu.build_span_options(
            driver="multi", devices=devices, sample_rate=12_775_000,
            span_choices=choices, overlap_percent=25.0, current_span=12_775_000,
        )
        self.assertEqual([item["kind"] for item in menu["options"]], ["overlap"] * 3)
        self.assertEqual(menu["selected"], 1)
        self.assertIn("мульти, 2 SDR", menu["options"][1]["label"])

    def test_uvd_receiver_does_not_count_as_panorama(self):
        devices = self._devices()
        devices[0]["work_role"] = "uvd"
        devices[1]["work_role"] = "spectrum"
        devices[1]["sample_rate"] = 3_200_000
        menu = self.span_menu.build_span_options(
            driver="multi", devices=devices, sample_rate=3_200_000,
            span_choices=[], current_span=3_200_000,
        )
        self.assertEqual(menu["options"][-1]["hz"], 3_200_000)
        self.assertTrue(all("мульти" not in item["label"] for item in menu["options"]))


class AudioFilterTests(unittest.TestCase):
    SR = 8000

    def _tone(self, freq: float, seconds: float = 1.0, amp: float = 0.3, phase: float = 0.0):
        w = 2.0 * math.pi * freq / self.SR
        return [amp * math.sin(w * i + phase) for i in range(int(self.SR * seconds))]

    @staticmethod
    def _tone_amp(samples, sr: int, freq: float) -> float:
        n = len(samples)
        acc_re = acc_im = 0.0
        step = 2.0 * math.pi * freq / sr
        for i, v in enumerate(samples):
            acc_re += v * math.cos(step * i)
            acc_im += v * math.sin(step * i)
        return 2.0 * math.hypot(acc_re, acc_im) / max(1, n)

    def _neutral(self):
        cfg = audio_filter.default_settings()
        cfg["highpass_hz"] = 0.0
        cfg["lowpass_hz"] = 0.0
        cfg["denoise"] = False
        cfg["normalize"] = False
        return cfg

    def test_defaults_and_normalization(self):
        cfg = audio_filter.default_settings()
        self.assertEqual(cfg["preset"], "custom")
        self.assertAlmostEqual(cfg["highpass_hz"], 120.0)
        self.assertAlmostEqual(cfg["lowpass_hz"], 3700.0)
        self.assertTrue(cfg["denoise"])
        self.assertAlmostEqual(cfg["denoise_strength"], 0.6)
        self.assertTrue(cfg["normalize"])
        self.assertFalse(cfg["declick"])
        self.assertFalse(cfg["agc"])
        self.assertEqual(len(cfg["eq"]), 10)
        self.assertFalse(cfg["bypass"])
        dirty = audio_filter.normalize_settings({
            "preset": "bogus", "denoise_strength": 9, "agc_target_db": 5,
            "eq": [99, -99], "highpass_hz": "nan",
        })
        self.assertEqual(dirty["preset"], "custom")
        self.assertEqual(dirty["denoise_strength"], 1.0)
        self.assertEqual(dirty["agc_target_db"], -3.0)
        self.assertEqual(dirty["eq"][0], 12.0)
        self.assertEqual(dirty["eq"][1], -12.0)
        self.assertEqual(dirty["eq"][2], 0.0)
        self.assertAlmostEqual(dirty["highpass_hz"], 120.0)
        self.assertTrue(dirty["denoise"])
        self.assertTrue(dirty["normalize"])

    def test_bypass_is_bit_exact(self):
        x = self._tone(1000, 0.2)
        cfg = audio_filter.default_settings()
        cfg["bypass"] = True
        cfg["agc"] = True
        cfg["normalize"] = True
        y, metrics = audio_filter.process(x, self.SR, cfg)
        self.assertFalse(metrics["active"])
        self.assertEqual(list(y), x)

    def test_bandpass_removes_out_of_band_and_dc(self):
        x = [a + b + c + 0.1 for a, b, c in zip(
            self._tone(50, 1.0, 0.1), self._tone(1000, 1.0, 0.3), self._tone(3800, 1.0, 0.2)
        )]
        cfg = self._neutral()
        cfg["highpass_hz"] = 300.0
        cfg["lowpass_hz"] = 3400.0
        y, _ = audio_filter.process(x, self.SR, cfg)
        self.assertAlmostEqual(sum(y) / len(y), 0.0, places=2)
        self.assertLess(self._tone_amp(y, self.SR, 50), 0.01)
        self.assertLess(self._tone_amp(y, self.SR, 3800), 0.05)
        self.assertAlmostEqual(self._tone_amp(y, self.SR, 1000), 0.3, delta=0.03)

    def test_notches_suppress_mains_and_tone(self):
        x = [a + b + c for a, b, c in zip(
            self._tone(50, 1.0, 0.2), self._tone(100, 1.0, 0.15), self._tone(3200, 1.0, 0.2)
        )]
        x = [v + s for v, s in zip(x, self._tone(1000, 1.0, 0.3))]
        cfg = self._neutral()
        cfg["notch50"] = True
        cfg["tone_notch"] = True
        cfg["tone_notch_hz"] = 3200.0
        y, _ = audio_filter.process(x, self.SR, cfg)
        self.assertLess(self._tone_amp(y, self.SR, 50), 0.02)
        self.assertLess(self._tone_amp(y, self.SR, 100), 0.03)
        self.assertLess(self._tone_amp(y, self.SR, 3200), 0.02)
        self.assertAlmostEqual(self._tone_amp(y, self.SR, 1000), 0.3, delta=0.03)

    def test_eq_boosts_and_cuts(self):
        x = [a + b for a, b in zip(self._tone(1000, 1.0, 0.2), self._tone(125, 1.0, 0.2))]
        cfg = self._neutral()
        cfg["eq"][2] = -9.0   # 125 Hz
        cfg["eq"][5] = 9.0    # 1 kHz
        y, _ = audio_filter.process(x, self.SR, cfg)
        self.assertGreater(self._tone_amp(y, self.SR, 1000), 0.45)
        self.assertLess(self._tone_amp(y, self.SR, 125), 0.12)

    def test_declick_removes_impulses(self):
        x = self._tone(300, 1.0, 0.3)
        x[1000] += 0.8
        x[2000:2003] = [0.9, -0.9, 0.9]
        cfg = self._neutral()
        cfg["declick"] = True
        y, metrics = audio_filter.process(x, self.SR, cfg)
        self.assertEqual(metrics["clicks"], 2)
        self.assertLess(max(abs(v) for v in y), 0.35)

    def test_denoise_auto_and_captured_profile(self):
        rng = __import__("random").Random(7)
        noise = [0.08 * rng.gauss(0.0, 1.0) for _ in range(self.SR)]
        clean = self._tone(1000, 1.0, 0.2)
        # first half is noise only, second half has the same noise + a tone
        x = noise[:self.SR // 2] + [
            n + c for n, c in zip(noise[self.SR // 2:], clean[self.SR // 2:])
        ]
        cfg = self._neutral()
        cfg["denoise"] = True
        cfg["denoise_strength"] = 0.6
        y, _ = audio_filter.process(x, self.SR, cfg)
        second_half = y[len(y) // 2:]
        self.assertAlmostEqual(self._tone_amp(second_half, self.SR, 1000), 0.2, delta=0.06)
        head = y[:len(y) // 4]
        self.assertLess(
            20.0 * math.log10(math.sqrt(sum(v * v for v in head) / len(head)) + 1e-9),
            -35.0,
        )
        profile = audio_filter.capture_noise_profile(x, self.SR, 0.0, 0.5)
        self.assertEqual(len(profile), audio_filter.stft_params(self.SR)[0] // 2 + 1)
        captured = audio_filter.process(x, self.SR, cfg, profile)[0]
        auto = audio_filter.process(x, self.SR, cfg, None)[0]
        self.assertGreater(max(abs(a - b) for a, b in zip(captured, auto)), 1e-4)

    def test_agc_and_limiter_and_normalize(self):
        x = self._tone(1000, 1.0, 0.01)
        cfg = self._neutral()
        cfg["agc"] = True
        cfg["agc_target_db"] = -16.0
        y, metrics = audio_filter.process(x, self.SR, cfg)
        rms_db = 20.0 * math.log10(math.sqrt(sum(v * v for v in y) / len(y)))
        self.assertAlmostEqual(rms_db, -16.0, delta=1.5)

        loud = self._tone(1000, 1.0, 0.78)
        cfg["agc_target_db"] = -3.0
        cfg["normalize"] = False
        y, metrics = audio_filter.process(loud, self.SR, cfg)
        self.assertLessEqual(max(abs(v) for v in y), 0.951)
        self.assertGreater(metrics["limited"], 0)

        quiet = self._tone(440, 1.0, 0.02)
        cfg = self._neutral()
        cfg["normalize"] = True
        y, _ = audio_filter.process(quiet, self.SR, cfg)
        self.assertAlmostEqual(max(abs(v) for v in y), audio_filter.NORMALIZE_PEAK, places=4)

    def test_pcm16_roundtrip_and_clip_metric(self):
        sr = self.SR
        pcm = array("h", [int(12000 * math.sin(2.0 * math.pi * 500 * i / sr)) for i in range(sr // 2)])
        pcm[10] = 32767
        pcm[11] = -32768
        cfg = self._neutral()
        out, metrics = audio_filter.process_pcm16(pcm, sr, cfg)
        self.assertEqual(len(out), len(pcm))
        self.assertEqual(metrics["clip_in"], 2)
        self.assertGreater(max(out), 11000)
        self.assertTrue(all(-32768 <= v <= 32767 for v in out))

    def test_average_spectrum_peaks_at_tone(self):
        x = self._tone(1000, 1.0, 0.5)
        spec = audio_filter.compute_average_spectrum(x, self.SR, 64)
        self.assertEqual(len(spec), 64)
        peak_idx = max(range(len(spec)), key=lambda i: spec[i])
        bin_center_hz = (peak_idx + 0.5) * (self.SR / 2.0) / 64.0
        self.assertAlmostEqual(bin_center_hz, 1000.0, delta=80.0)
        self.assertGreater(spec[peak_idx], -12.0)

    def test_auto_profile_ignores_digital_silence(self):
        rng = __import__("random").Random(11)
        noise = [0.08 * rng.gauss(0.0, 1.0) for _ in range(self.SR // 2)]
        tone = self._tone(1000, 0.5, 0.2)
        body = noise + [n + c for n, c in zip(noise, tone)]
        silence = [0.0] * (self.SR // 2)
        x = silence + body + silence  # leading/trailing digital silence must not become the profile
        cfg = self._neutral()
        cfg["denoise"] = True
        cfg["denoise_strength"] = 0.6
        y, _ = audio_filter.process(x, self.SR, cfg)
        noise_part = y[int(0.62 * self.SR):int(0.95 * self.SR)]
        noise_db = 20.0 * math.log10(
            math.sqrt(sum(v * v for v in noise_part) / len(noise_part)) + 1e-9
        )
        self.assertLess(noise_db, -35.0)
        tone_part = y[int(1.15 * self.SR):int(1.45 * self.SR)]
        self.assertAlmostEqual(self._tone_amp(tone_part, self.SR, 1000), 0.2, delta=0.07)

    def test_pure_python_matches_numpy(self):
        if audio_filter._np is None:
            self.skipTest("numpy not installed")
        x = [a + b + (0.02 if i % 7 == 0 else 0.0) for i, (a, b) in enumerate(zip(
            self._tone(700, 0.5, 0.2), self._tone(50, 0.5, 0.05)
        ))]
        cfg = self._neutral()
        cfg["highpass_hz"] = 120.0
        cfg["lowpass_hz"] = 3400.0
        cfg["denoise"] = True
        cfg["denoise_strength"] = 0.5
        cfg["declick"] = True
        fast, m_fast = audio_filter.process(x, self.SR, cfg)
        np_backup = audio_filter._np
        try:
            audio_filter._np = None
            slow, m_slow = audio_filter.process(x, self.SR, cfg)
            prof_fast = audio_filter.capture_noise_profile(x, self.SR, 0.0, 0.2)
        finally:
            audio_filter._np = np_backup
        prof_slow = audio_filter.capture_noise_profile(x, self.SR, 0.0, 0.2)
        self.assertEqual(m_fast["clicks"], m_slow["clicks"])
        self.assertLess(max(abs(a - b) for a, b in zip(fast, slow)), 1e-6)
        self.assertLess(max(abs(a - b) for a, b in zip(prof_fast, prof_slow)), 1e-6)


class LiveFilterTests(unittest.TestCase):
    SR = live_filter.LIVE_SAMPLE_RATE

    @staticmethod
    def _stream(mode: str, signal) -> list[float]:
        f = live_filter.LiveAudioFilter(mode)
        out = bytearray()
        for i in range(0, len(signal), 640):
            chunk = array("h", signal[i:i + 640])
            out.extend(f.process_pcm16(chunk.tobytes()))
        samples = array("h")
        samples.frombytes(bytes(out))
        return [v / 32768.0 for v in samples]

    def test_modes_default_off_and_normalization(self):
        self.assertEqual(live_filter.normalize_live_mode(None), "off")
        self.assertEqual(live_filter.normalize_live_mode("bogus"), "off")
        self.assertEqual(live_filter.LIVE_MODES[0][0], "off")
        self.assertEqual(live_filter.LIVE_MODES[0][1], "Вимкнено")
        self.assertIn(("custom", "Користувацький…"), live_filter.LIVE_MODES)
        pcm = array("h", [100, -200, 300, -400]).tobytes()
        f = live_filter.LiveAudioFilter()
        self.assertEqual(f.mode, "off")
        self.assertEqual(f.process_pcm16(pcm), pcm)

    def test_custom_defaults_are_neutral_noop(self):
        cfg = live_filter.default_live_custom_settings()
        self.assertEqual(cfg["preset"], "custom")
        self.assertEqual(cfg["highpass_hz"], 0.0)
        self.assertEqual(cfg["lowpass_hz"], 0.0)
        self.assertFalse(cfg["denoise"])
        self.assertFalse(cfg["normalize"])
        raw = bytes([0x10, 0x00, 0xf0, 0xff, 0x20, 0x00])
        f = live_filter.LiveAudioFilter("custom")
        self.assertEqual(f.mode, "custom")
        self.assertEqual(f.process_pcm16(raw), raw)
        # an untouched copy of the analysis default must not be applied as a live preset
        migrated = live_filter.normalize_live_custom_settings(audio_filter.default_settings())
        self.assertEqual(migrated, cfg)
        # user-configured settings survive (e.g. HP 120 / LP 3700 + gate, normalize off)
        configured = dict(cfg, highpass_hz=120.0, lowpass_hz=3700.0, denoise=True)
        self.assertEqual(live_filter.normalize_live_custom_settings(configured)["denoise"], True)

    def test_custom_settings_stream_and_update(self):
        import random
        rng = random.Random(3)
        n = self.SR * 2
        pcm = [max(-32768, min(32767, int(round(0.05 * rng.gauss(0, 1) * 32768)))) for _ in range(n)]
        for i in range(n // 2, n):
            v = pcm[i] / 32768.0 + 0.2 * math.sin(2.0 * math.pi * 1000.0 * i / self.SR)
            pcm[i] = max(-32768, min(32767, int(round(v * 32767))))
        cfg = audio_filter.default_settings()
        cfg.update({
            "preset": "custom", "highpass_hz": 180.0, "lowpass_hz": 3200.0,
            "notch50": True, "tone_notch": True, "tone_notch_hz": 2500.0,
            "declick": True, "denoise": True, "denoise_strength": 0.7,
            "agc": True, "agc_target_db": -18.0,
            "eq": [4.0, -3.0, 0.0, 2.0, 0.0, 1.0, 0.0, -2.0, 0.0, 0.0],
        })
        f = live_filter.LiveAudioFilter("custom", cfg)
        out = bytearray()
        raw = array("h", pcm).tobytes()
        for i in range(0, len(raw), 1280):
            out.extend(f.process_pcm16(raw[i:i + 1280]))
        self.assertEqual(len(out), len(raw))
        samples = array("h")
        samples.frombytes(bytes(out))
        self.assertEqual(len(samples), n)
        self.assertNotEqual(list(samples), pcm)
        # set_custom_settings updates the running custom filter
        cfg2 = dict(cfg)
        cfg2["denoise"] = False
        f.set_custom_settings(cfg2)
        self.assertEqual(f.mode, "custom")
        self.assertFalse(f.custom_settings()["denoise"])

    def test_speech_gate_suppresses_stationary_noise(self):
        import random
        rng = random.Random(5)
        n = self.SR * 2
        pcm = [max(-32768, min(32767, int(round(0.05 * rng.gauss(0.0, 1.0) * 32768)))) for _ in range(n)]
        y = self._stream("speech", pcm)
        tail = y[self.SR:]  # after adaptive profile warm-up
        rms_db = 20.0 * math.log10(math.sqrt(sum(v * v for v in tail) / len(tail)) + 1e-9)
        self.assertLess(rms_db, -45.0)
        self.assertEqual(len(y), n)

    def test_band_modes_filter_live_stream(self):
        n = self.SR
        def tone(freq):
            w = 2.0 * math.pi * freq / self.SR
            return [int(round(0.3 * math.sin(w * i) * 32767)) for i in range(n)]
        def rms_db(y, start=0.3):
            seg = y[int(start * self.SR):]
            return 20.0 * math.log10(math.sqrt(sum(v * v for v in seg) / len(seg)) + 1e-9)
        low = rms_db(self._stream("voice", tone(100)))
        mid = rms_db(self._stream("voice", tone(1000)))
        self.assertLess(low, mid - 15.0)
        # speech-like bursts survive the gate while pauses are cleaned
        import random
        rng = random.Random(9)
        n = self.SR * 3
        pcm = []
        for i in range(n):
            t = i / self.SR
            tone_part = 0.3 * math.sin(2.0 * math.pi * 1000.0 * t) if (t % 0.6) < 0.3 else 0.0
            v = 0.05 * rng.gauss(0.0, 1.0) + tone_part
            pcm.append(max(-32768, min(32767, int(round(v * 32767)))))
        speech = self._stream("speech", pcm)
        self.assertEqual(len(speech), n)
        on = speech[int(1.9 * self.SR):int(2.0 * self.SR)]
        off = speech[int(2.2 * self.SR):int(2.3 * self.SR)]
        on_db = 20.0 * math.log10(math.sqrt(sum(v * v for v in on) / len(on)) + 1e-9)
        off_db = 20.0 * math.log10(math.sqrt(sum(v * v for v in off) / len(off)) + 1e-9)
        self.assertGreater(on_db, -22.0)
        self.assertLess(off_db, -38.0)


if __name__ == "__main__":
    unittest.main(verbosity=2)
