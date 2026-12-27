# SPDX-License-Identifier: GPL-3.0-or-later
"""Local smoke/e2e test for the Rust server (mock backend).

Usage: python e2e_mock.py http://127.0.0.1:47491
"""
import asyncio
import json
import sys
import time
import urllib.request

import websockets

BASE = sys.argv[1] if len(sys.argv) > 1 else "http://127.0.0.1:47491"
WS = BASE.replace("http://", "ws://") + "/ws"


def get_json(path):
    with urllib.request.urlopen(BASE + path, timeout=5) as r:
        return r.status, json.loads(r.read().decode("utf-8"))


def post_json(path, data):
    req = urllib.request.Request(BASE + path, data=json.dumps(data).encode(), headers={"Content-Type": "application/json"}, method="POST")
    with urllib.request.urlopen(req, timeout=5) as r:
        return r.status, json.loads(r.read().decode("utf-8"))


async def main():
    code, health = get_json("/api/health")
    print("health:", code, health.get("ok"), health.get("version"), health.get("backend"), health.get("engine"))
    profile = {
        "name": "rust-e2e", "ignored_freqs": [], "squelch_db": 6.0, "min_signal_ms": 300,
        "hang_ms": 600, "settle_ms": 20, "measure_ms": 300, "max_record_seconds": 3,
        "entries": [
            {"kind": "freq", "freq": 145_500_000, "step": 12500, "mode": "nfm", "name": "T1", "enabled": True},
            {"kind": "freq", "freq": 145_512_500, "step": 12500, "mode": "nfm", "name": "T2", "enabled": True},
            {"kind": "freq", "freq": 145_525_000, "step": 12500, "mode": "nfm", "name": "T3", "enabled": True},
            {"kind": "freq", "freq": 145_537_500, "step": 12500, "mode": "nfm", "name": "T4", "enabled": True},
        ],
    }
    code, p = post_json("/api/profile", profile)
    print("POST /api/profile:", code, p.get("name"), len(p.get("entries", [])))

    counts = {"hello": 0, "state": 0, "spectrum": 0, "audio": 0, "audio_bin": 0, "signal_start": 0, "signal_end": 0, "signal_discard": 0, "error": 0, "warn": 0, "other": 0}
    rec_ids = set()
    wav_bytes = 0
    started = time.monotonic()
    async with websockets.connect(WS, max_size=8 * 1024 * 1024) as ws:
        hello = json.loads(await asyncio.wait_for(ws.recv(), 5))
        counts["hello"] += 1
        print("hello:", hello.get("type"), hello.get("version"), "devices=", len(hello.get("devices", [])), "record_filter_keys=", len(hello.get("record_filter", {})))
        await ws.send(json.dumps({"type": "start"}))
        await ws.send(json.dumps({"type": "spectrum_config", "fft": 1024}))
        deadline = time.monotonic() + 9.0
        while time.monotonic() < deadline:
            try:
                msg = await asyncio.wait_for(ws.recv(), 0.5)
            except asyncio.TimeoutError:
                continue
            if isinstance(msg, bytes):
                counts["audio_bin"] += 1
                wav_bytes += len(msg)
                continue
            obj = json.loads(msg)
            t = obj.get("type", "other")
            if t in counts:
                counts[t] += 1
            else:
                counts["other"] += 1
            if t in ("signal_start", "signal_end"):
                rec = obj.get("recording", {})
                if rec.get("id"):
                    rec_ids.add(rec["id"])
                if t == "signal_end":
                    print("  signal_end:", rec.get("freq"), rec.get("mode"), rec.get("name"), "dur_ms=", rec.get("duration_ms"), "size=", rec.get("size_bytes"))
            elif t == "signal_start":
                print("  signal_start:", obj.get("recording", {}).get("freq"), obj.get("recording", {}).get("name"))
            elif t == "error":
                print("  ERROR:", obj.get("message"))
        await ws.send(json.dumps({"type": "stop"}))
        await asyncio.sleep(0.3)

    print("ws counts:", counts, "unique recordings:", len(rec_ids), "audio bytes received:", wav_bytes, f"elapsed={time.monotonic()-started:.1f}s")
    code, recs = get_json("/api/recordings?limit=10")
    print("GET /api/recordings:", code, "count=", len(recs))
    ok = counts["hello"] == 1 and counts["spectrum"] > 5 and counts["signal_end"] >= 1 and len(recs) >= 1
    if recs:
        rec = recs[0]
        print("newest:", rec.get("id"), rec.get("freq"), rec.get("name"), rec.get("duration_ms"), rec.get("size_bytes"), rec.get("started_at"))
        url = BASE + f"/api/recordings/{rec['id']}/audio"
        with urllib.request.urlopen(url, timeout=5) as r:
            data = r.read()
        print("GET audio:", len(data), "header=", data[:4], data[8:12], "match=", len(data) == rec.get("size_bytes"))
        req = urllib.request.Request(url, headers={"Range": "bytes=0-43"})
        with urllib.request.urlopen(req, timeout=5) as r:
            part = r.read()
            print("Range 0-43:", r.status, r.headers.get("Content-Range"), len(part), part[:4])
        ok = ok and len(data) == rec.get("size_bytes") and data[:4] == b"RIFF" and len(part) == 44
    code, health = get_json("/api/health")
    print("final health:", health.get("ok"), "recordings=", health.get("recordings"), "clients=", health.get("clients"))
    print("E2E", "OK" if ok else "FAILED")
    return 0 if ok else 1


if __name__ == "__main__":
    sys.exit(asyncio.run(main()))
