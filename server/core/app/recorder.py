# SPDX-License-Identifier: GPL-3.0-or-later
"""Minimal streaming WAV writer (PCM16, mono)."""
from __future__ import annotations

import struct
from pathlib import Path


def wav_header(sample_rate: int, channels: int, bits: int, data_size: int) -> bytes:
    block_align = channels * bits // 8
    byte_rate = sample_rate * block_align
    return struct.pack(
        "<4sI4s4sIHHIIHH4sI",
        b"RIFF", 36 + data_size, b"WAVE",
        b"fmt ", 16, 1, channels, sample_rate,
        byte_rate, block_align, bits,
        b"data", data_size,
    )


class WavWriter:
    """Writes a 44-byte header up front and patches the sizes on close."""

    def __init__(self, path: Path, sample_rate: int = 16000, channels: int = 1) -> None:
        path.parent.mkdir(parents=True, exist_ok=True)
        self.path = path
        self._sr = sample_rate
        self._ch = channels
        self._f = open(path, "wb")
        self._f.write(b"\x00" * 44)
        self.data_bytes = 0
        self.closed = False

    def write(self, pcm: bytes) -> None:
        if self.closed or not pcm:
            return
        self._f.write(pcm)
        self.data_bytes += len(pcm)

    def close(self) -> int:
        if self.closed:
            return self.data_bytes
        self.closed = True
        header = wav_header(self._sr, self._ch, 16, self.data_bytes)
        self._f.seek(0)
        self._f.write(header)
        self._f.close()
        return self.data_bytes
