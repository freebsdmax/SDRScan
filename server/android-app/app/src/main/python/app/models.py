# SPDX-License-Identifier: GPL-3.0-or-later
"""Data models shared by the API, scanner engine and client."""
from __future__ import annotations

from datetime import datetime
from typing import Literal

from . import _pydantic_compat  # noqa: F401  (pydantic v1 shim on Android)
from pydantic import BaseModel, Field, model_validator

Mode = Literal["nfm", "am", "usb", "lsb", "wfm", "p25", "dmr", "nxdn", "nxdn96"]


class ScanEntry(BaseModel):
    """One line of a scan profile: a single frequency or a range."""

    kind: Literal["freq", "range"] = "freq"
    freq: int | None = Field(default=None, ge=100_000, le=9_000_000_000)
    start: int | None = Field(default=None, ge=100_000, le=9_000_000_000)
    end: int | None = Field(default=None, ge=100_000, le=9_000_000_000)
    step: int = Field(default=12_500, ge=1_000, le=5_000_000)
    mode: Mode = "nfm"
    name: str | None = None
    enabled: bool = True
    # Full-span "band search": for a single-frequency entry, park the LO on
    # `freq`, observe the whole receiver span around it and record any signal
    # found there at its real frequency.  Range entries ignore the flag.
    band_search: bool = False

    @model_validator(mode="after")
    def _validate(self) -> "ScanEntry":
        if self.kind == "freq":
            if self.freq is None:
                raise ValueError("freq is required for kind=freq")
        else:
            if self.start is None or self.end is None:
                raise ValueError("start and end are required for kind=range")
            if self.end <= self.start:
                raise ValueError("end must be greater than start")
            self.band_search = False
        return self


class ScanProfile(BaseModel):
    name: str = "default"
    entries: list[ScanEntry] = Field(default_factory=list)
    # Frequencies still scanned/visible but never recorded (exact Hz values).
    ignored_freqs: list[int] = Field(default_factory=list)
    # squelch is expressed in dB above the tracked noise floor
    squelch_db: float = Field(default=8.5, ge=0.0, le=60.0)
    min_signal_ms: int = Field(default=400, ge=0, le=60_000)
    hang_ms: int = Field(default=1200, ge=0, le=60_000)
    settle_ms: int = Field(default=60, ge=0, le=5_000)
    measure_ms: int = Field(default=80, ge=10, le=5_000)
    # 0 means "use the server default" (server settings, "Макс. запис, с")
    max_record_seconds: int = Field(default=0, ge=0, le=3_600)


class SdrInfo(BaseModel):
    id: str
    name: str
    driver: str
    min_freq: int
    max_freq: int
    sample_rate: int
    connected: bool = True
    tuner: str = ""
    max_sample_rate: int = 2_400_000
    # current RF gain in dB; None means the dongle's automatic gain control
    gain_db: float | None = None


class RecordingInfo(BaseModel):
    id: str
    sdr: str
    freq: int
    mode: str = "nfm"
    name: str | None = None
    started_at: datetime
    ended_at: datetime | None = None
    duration_ms: int = 0
    peak_snr: float | None = None
    rssi: float | None = None
    codec: str = "pcm_s16le"
    sample_rate: int = 16000
    channels: int = 1
    size_bytes: int = 0
    path: str = ""
    # Wideband multi-channel recordings are written entirely by the server;
    # clients must not expect per-recording live audio or mirror them locally.
    wideband: bool = False


def public_recording(rec: RecordingInfo) -> dict:
    """Serialisable recording without the internal filesystem path."""
    return rec.model_dump(mode="json", exclude={"path"})


def default_profile() -> ScanProfile:
    """Fresh installs start with an empty scan list."""
    return ScanProfile(
        name="default",
        entries=[],
    )
