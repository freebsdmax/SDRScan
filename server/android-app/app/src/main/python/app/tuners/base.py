# SPDX-License-Identifier: GPL-3.0-or-later
"""Abstract SDR device interface."""
from __future__ import annotations

import asyncio
import contextlib
from abc import ABC, abstractmethod
from dataclasses import dataclass
from typing import Callable, TypeVar

from ..models import SdrInfo


def parse_option_bool(value: object) -> bool | None:
    """Parse a JSON/UI boolean option; None means invalid."""
    if isinstance(value, bool):
        return value
    if isinstance(value, (int, float)):
        return bool(value)
    if isinstance(value, str):
        text = value.strip().lower()
        if text in ("1", "true", "yes", "on"):
            return True
        if text in ("0", "false", "no", "off", ""):
            return False
    return None


def parse_option_int(value: object, lo: int, hi: int) -> int | None:
    """Parse a bounded integer option; None means invalid/out of range."""
    if value is None or isinstance(value, bool):
        return None
    try:
        text = value.strip().replace(",", ".") if isinstance(value, str) else value
        parsed = int(round(float(text)))
    except (TypeError, ValueError):
        return None
    if parsed < lo or parsed > hi:
        return None
    return parsed

_T = TypeVar("_T")


async def run_dsp_thread(func: Callable[[], _T]) -> _T:
    """Run synchronous DSP in a worker thread, cancellation-safe.

    If the asyncio task is cancelled (Stop/close), the worker thread cannot be
    interrupted mid-convolution.  Wait for it before propagating cancellation
    so device buffers/USB handles are never closed or freed underneath it.
    """
    loop = asyncio.get_running_loop()
    future = loop.run_in_executor(None, func)
    try:
        return await asyncio.shield(future)
    except asyncio.CancelledError:
        with contextlib.suppress(BaseException):
            await future
        raise

# RF panorama (waterfall) parameters shared by the devices and the scan engine.
# The panorama is sent in dB *above the tracked noise floor*: 0 dB is the noise
# level, signals stand out as positive peaks.
SPECTRUM_BINS = 1024
SPECTRUM_LO_DB = -10.0
SPECTRUM_HI_DB = 30.0

# Digital voice modes handled by the external DSD-FME decoder (see app/decoder.py).
DIGITAL_MODES = ("p25", "dmr", "nxdn", "nxdn96")

# Demodulator channel bandwidth (Hz) used when the client has not chosen one.
DEFAULT_BANDWIDTHS = {
    "nfm": 12_500,
    "am": 9_000,
    "usb": 3_000,
    "lsb": 3_000,
    "wfm": 200_000,
    "p25": 12_500,
    "dmr": 12_500,
    "nxdn": 8_000,
    "nxdn96": 12_500,
}


@dataclass
class AudioChunk:
    """A block of demodulated PCM16 mono audio plus a signal level."""

    pcm: bytes
    rssi: float      # dBFS of the raw IQ / audio block
    ts: float        # unix timestamp
    # Optional RF panorama around the tuned frequency: one uint8 per bin,
    # 0 -> SPECTRUM_LO_DB, 255 -> SPECTRUM_HI_DB (see tuners.rtltcp).
    spectrum: bytes | None = None
    spectrum_bins: int = 0
    spectrum_span_hz: float = 0.0
    # Estimated noise power (dBFS) in the demodulator channel bandwidth;
    # used for a meaningful SNR while listening to a steady signal.
    noise_db: float | None = None
    # Digital modes: 48 kHz discriminator PCM16LE (not final audio).  The scan
    # engine feeds it to the DSD-FME decoder and gets decoded voice back.
    digital_pcm: bytes | None = None
    digital_mode: str | None = None
    # Raw interleaved cu8 IQ block from rtl_tcp; used by the IQ recorder.
    iq_cu8: bytes | None = None
    # Raw complex64 IQ block shared with wideband virtual channels when the
    # receiver is not an 8-bit rtl_tcp stream (e.g. 16-bit Fobos SDR).
    # ``raw_iq_scale`` divides its sample values back to the +-1 range.
    raw_iq: object | None = None
    raw_iq_scale: float = 1.0
    # Unflattened per-bin PSD in dBFS (numpy float array) plus its span; used
    # by the multi-device panorama stitcher.  Single-device clients only see
    # the mapped uint8 ``spectrum`` above.
    psd_db: object | None = None
    psd_span_hz: float = 0.0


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

    def gain_max_db(self) -> float:
        """Full-scale RF gain of this receiver for the spectrum slider."""
        return 50.0

    def gain_profile(self) -> dict | None:
        """Current LNA/VGA/AMP gain controls for drivers that expose them."""
        return None

    async def set_gain_profile(
        self,
        lna_db: float | None = None,
        vga_db: float | None = None,
        amp: bool | None = None,
    ) -> bool:
        """Set separate LNA/VGA/AMP stages (HackRF, Fobos)."""
        return False

    async def set_device_gain_profile(
        self,
        dev_id: str | None,
        lna_db: float | None = None,
        vga_db: float | None = None,
        amp: bool | None = None,
    ) -> bool:
        if dev_id not in (None, "") and str(dev_id) != str(self.info.id):
            return False
        return await self.set_gain_profile(lna_db=lna_db, vga_db=vga_db, amp=amp)

    def hardware_options(self) -> dict:
        """Extra hardware controls (bias tee, filters, PPM, ...)."""
        return {}

    async def set_hardware_option(self, key: str, value: object) -> bool:
        """Set one hardware option by name; unknown options return False."""
        return False

    async def set_device_option(
        self, dev_id: str | None, key: str, value: object
    ) -> bool:
        if dev_id not in (None, "") and str(dev_id) != str(self.info.id):
            return False
        return await self.set_hardware_option(key, value)
