# SPDX-License-Identifier: GPL-3.0-or-later
"""Calibrate the noise/voice/tone thresholds on real WAV files."""
from __future__ import annotations

import glob
import os
import sys
import wave

import numpy as np

sys.path.insert(0, r"D:\sdrscan\server\core")
from app.analysis import features  # noqa: E402


def chunk_features(data: np.ndarray) -> list[tuple[float, float, float, float]]:
    result = []
    for offset in range(0, min(len(data), 16000 * 2), 1092):
        block = data[offset:offset + 1092]
        if len(block) < 400:
            break
        result.append(features(block.astype(np.int16).tobytes()))
    return result


def describe(label: str, values: list[tuple[float, float, float, float]]) -> None:
    if not values:
        print(label, "no data")
        return
    flat = np.array([v[1] for v in values])
    tone = np.array([v[2] for v in values])
    zcr = np.array([v[3] for v in values])
    print(
        f"{label:30s} flat p50={np.percentile(flat,50):.3f} "
        f"p90={np.percentile(flat,90):.3f}  "
        f"tone p50={np.percentile(tone,50):.3f}  "
        f"zcr p10={np.percentile(zcr,10):.3f} p50={np.percentile(zcr,50):.3f} "
        f"p90={np.percentile(zcr,90):.3f}"
    )


rng = np.random.default_rng(1)
white = (rng.normal(0, 3000, 16000 * 2)).astype(np.int16)
describe("synthetic white noise", chunk_features(white))

t = np.arange(16000 * 2) / 16000.0
tone = (8000 * np.sin(2 * np.pi * 1000 * t)).astype(np.int16)
describe("synthetic 1 kHz tone", chunk_features(tone))

speechish = (
    6000 * np.sin(2 * np.pi * 180 * t)
    + 3000 * np.sin(2 * np.pi * 540 * t)
    + 1500 * np.sin(2 * np.pi * 1200 * t)
    + rng.normal(0, 300, t.size)
).astype(np.int16)
describe("synthetic voiced", chunk_features(speechish))

files = sorted(glob.glob(os.path.expandvars(
    r"%LOCALAPPDATA%\SdrScan\recordings\**\*.wav"), recursive=True))
print("files:", len(files))
for path in files[-20:]:
    try:
        with wave.open(path) as wav:
            if wav.getframerate() != 16000:
                continue
            data = np.frombuffer(wav.readframes(min(wav.getnframes(), 16000 * 2)),
                                 dtype=np.int16)
    except Exception as exc:  # noqa: BLE001
        print("skip", path, exc)
        continue
    describe(os.path.basename(path)[:28], chunk_features(data))
