"""Abstract SDR device interface."""
from __future__ import annotations

from abc import ABC, abstractmethod
from dataclasses import dataclass

from ..models import SdrInfo


@dataclass
class AudioChunk:
    """A block of demodulated PCM16 mono audio plus a signal level."""

    pcm: bytes
    rssi: float      # dBFS of the raw IQ / audio block
    ts: float        # unix timestamp


class SdrDevice(ABC):
    info: SdrInfo

    @abstractmethod
    async def open(self) -> None: ...

    @abstractmethod
    async def close(self) -> None: ...

    @abstractmethod
    async def tune(self, freq: int, mode: str) -> None: ...

    @abstractmethod
    async def read(self) -> AudioChunk:
        """Return the next audio block. Raises on a broken connection."""
