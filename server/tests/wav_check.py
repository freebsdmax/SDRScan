# SPDX-License-Identifier: GPL-3.0-or-later
"""Verify that every stored recording is a valid WAV with sane duration."""
from __future__ import annotations

import io
import json
import sys
import urllib.request
import wave

base = sys.argv[1] if len(sys.argv) > 1 else "http://127.0.0.1:47391"
items = json.load(urllib.request.urlopen(f"{base}/api/recordings?limit=20"))
if not items:
    raise SystemExit("no recordings found")

for item in items:
    data = urllib.request.urlopen(f"{base}/api/recordings/{item['id']}/audio").read()
    with wave.open(io.BytesIO(data)) as wav:
        seconds = wav.getnframes() / wav.getframerate()
        print(
            f"{item['freq'] / 1e6:>10.4f} MHz  "
            f"{wav.getframerate()} Hz  {seconds:5.2f}s  "
            f"{wav.getnchannels()}ch  {wav.getsampwidth() * 8}bit  "
            f"{len(data)} bytes"
        )
        assert wav.getsampwidth() == 2
        assert wav.getframerate() == 16000
        assert abs(seconds * 1000 - item["duration_ms"]) < 150

# range request
req = urllib.request.Request(
    f"{base}/api/recordings/{items[0]['id']}/audio",
    headers={"Range": "bytes=0-43"},
)
with urllib.request.urlopen(req) as response:
    head = response.read()
    print("range status:", response.status, "content-range:", response.headers.get("Content-Range"))
    assert response.status == 206
    assert head[:4] == b"RIFF" and head[8:12] == b"WAVE"

print("WAV check OK")
