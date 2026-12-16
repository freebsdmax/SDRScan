"""Data models shared by the API, scanner engine and client (pydantic v1)."""
from __future__ import annotations

from datetime import datetime
from typing import Literal

from pydantic import BaseModel, Field, root_validator

Mode = Literal["nfm", "am", "usb", "lsb", "wfm", "p25", "dmr", "nxdn", "nxdn96"]


class CompatModel(BaseModel):
    """Pydantic v1 model with the few v2 methods used by the shared code."""

    def model_dump(self, **kwargs):
        kwargs.pop("mode", None)
        return self.dict(**kwargs)

    def model_dump_json(self, **kwargs):
        kwargs.pop("mode", None)
        return self.json(**kwargs)

    @classmethod
    def model_validate(cls, obj):
        return cls.parse_obj(obj)

    @classmethod
    def model_validate_json(cls, data):
        return cls.parse_raw(data)


class ScanEntry(CompatModel):
    """One line of a scan profile: a single frequency or a range."""

    kind: Literal["freq", "range"] = "freq"
    freq: int | None = Field(default=None, ge=100_000, le=2_000_000_000)
    start: int | None = Field(default=None, ge=100_000, le=2_000_000_000)
    end: int | None = Field(default=None, ge=100_000, le=2_000_000_000)
    step: int = Field(default=12_500, ge=1_000, le=5_000_000)
    mode: Mode = "nfm"
    name: str | None = None
    enabled: bool = True

    @root_validator(skip_on_failure=True)
    def _validate(cls, values):  # noqa: N805
        if values.get("kind") == "freq":
            if values.get("freq") is None:
                raise ValueError("freq is required for kind=freq")
        else:
            start = values.get("start")
            end = values.get("end")
            if start is None or end is None:
                raise ValueError("start and end are required for kind=range")
            if end <= start:
                raise ValueError("end must be greater than start")
        return values


class ScanProfile(CompatModel):
    name: str = "default"
    entries: list[ScanEntry] = Field(default_factory=list)
    # squelch is expressed in dB above the tracked noise floor
    squelch_db: float = Field(default=6.0, ge=0.0, le=60.0)
    min_signal_ms: int = Field(default=400, ge=0, le=60_000)
    hang_ms: int = Field(default=1200, ge=0, le=60_000)
    settle_ms: int = Field(default=60, ge=0, le=5_000)
    measure_ms: int = Field(default=80, ge=10, le=5_000)
    # 0 means "use the server default"
    max_record_seconds: int = Field(default=0, ge=0, le=3_600)


class SdrInfo(CompatModel):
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


class RecordingInfo(CompatModel):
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


def public_recording(rec: RecordingInfo) -> dict:
    """JSON-safe dict without the internal filesystem path (pydantic v1)."""
    data = rec.dict(exclude={"path"})
    for key in ("started_at", "ended_at"):
        value = data.get(key)
        if isinstance(value, datetime):
            data[key] = value.isoformat()
    return data


def default_profile() -> ScanProfile:
    """A small demo profile so a fresh install has something to scan."""
    return ScanProfile(
        name="demo",
        entries=[
            ScanEntry(kind="freq", freq=145_500_000, mode="nfm", name="VHF call"),
            ScanEntry(kind="range", start=433_050_000, end=433_550_000, step=25_000,
                      mode="nfm", name="PMR446"),
            ScanEntry(kind="range", start=446_006_250, end=446_193_750, step=12_500,
                      mode="nfm", name="dPMR"),
        ],
    )
