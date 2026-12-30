# SPDX-License-Identifier: GPL-3.0-or-later
"""Prototype wideband scanner: monitor several profile frequencies inside one
receiver span and record each independently.

The existing scanner tunes the SDR to one frequency and records one signal at
a time.  Here the receiver is parked in the middle of a small group of profile
frequencies; every virtual channel demodulates its own software VFO offset from
the shared raw IQ block and runs its own squelch/classification/WAV recorder.
Only RTL-SDR (RtltcpDevice) streams are supported by the prototype; anything
else falls back to the normal sequential scanner.
"""
from __future__ import annotations

import asyncio
import contextlib
import logging
import math
import time
import uuid
from collections import deque
from datetime import datetime, timezone

import numpy as np

from . import analysis, config
from .models import RecordingInfo, public_recording
from .recorder import WavWriter, wav_header
from .tuners.base import (
    DIGITAL_MODES,
    SPECTRUM_HI_DB,
    SPECTRUM_LO_DB,
    AudioChunk,
    run_dsp_thread,
)
from .tuners.multi import MultiDevice, MultiScanSlotView
from .tuners.rtltcp import RtltcpDevice, native_channel_parallel, parse_cu8_iq

log = logging.getLogger("sdrscan.wideband")

# Optimistic candidate recording.  Clear voice/tone is confirmed after
# ~0.3 s; a candidate that is still unconfirmed is kept up to
# CANDIDATE_WEAK_TIMEOUT_S so a faint voice under loud static can show up
# through the gate's ~0.76 s co-modulation window before the channel is
# given up for this sweep.
CANDIDATE_CONFIRM_S = 0.30
CANDIDATE_WEAK_MIN_S = 0.78
CANDIDATE_WEAK_TIMEOUT_S = 1.30
# Minimum gate-evaluated audio (seconds) before a candidate may be confirmed
# and the signal-classified share is measured over that whole window.  A
# short sliding window of 6 blocks was far too easy to fool with band-limited
# WFM static on HackRF (one stale false "voice" evaluation fills several
# tiny blocks and reaches 33 %).
CANDIDATE_EVIDENCE_S = 0.60
# A pure tone (CW/beacon/test-tone) is unambiguous and may confirm earlier.
CANDIDATE_TONE_EVIDENCE_S = 0.08
# Multi-tile plans normally rotate to the next tile after ~1-2 s.  While a
# candidate is being decided or a recording is actually running, the current
# tile is kept so one transmission becomes one continuous file instead of
# 1.5 s fragments.  The extra hold covers the configured maximum recording
# length plus a small margin (and never less than this floor).
TILE_BUSY_EXTRA_S = 20.0
TILE_BUSY_MARGIN_S = 5.0
# Once a candidate is confirmed, keep the WAV open while the demodulated SNR
# stays near the squelch.  The audio classifier is only a gate for STARTING a
# recording: WFM music/speech and compressed streams are often classified as
# "noise" for >hang_ms and used to cut continuous stations into 2-16 s files.
# A 2 dB hold hysteresis absorbs brief fades of weak stations; hang_ms still
# closes the file once the signal really disappears.
RECORD_HOLD_HYSTERESIS_DB = 2.0


def channel_guard_hz(bw_hz: float) -> float:
    """Frequency separation that still belongs to the same wideband signal.

    Narrow channels keep the legacy 0.55x guard so adjacent 12.5 kHz NFM
    channels stay distinct.  Wide WFM channels (200 kHz) use 0.75x: profile
    grid points offset +/-112.5 kHz from one WFM station are still inside its
    channel and previously slipped past the 110 kHz guard, causing the same
    station to be recorded twice.
    """
    bw = max(1000.0, float(bw_hz))
    return bw * 0.75 if bw >= 100_000.0 else bw * 0.55


def _effective_max_record_s(engine) -> float:
    """Effective recording limit in seconds (profile -> config -> 300 s)."""
    try:
        value = int(getattr(engine.profile, "max_record_seconds", 0) or 0)
    except Exception:  # noqa: BLE001
        value = 0
    if value <= 0:
        try:
            value = int(getattr(config, "MAX_RECORD_SECONDS", 300) or 300)
        except Exception:  # noqa: BLE001
            value = 300
    return float(value)


def recording_fits_visit(
    elapsed_s: float,
    visit_s: float,
    busy_extra_s: float,
    hold_s: float,
    max_record_s: float,
) -> bool:
    """Whether a candidate started now can finish a full recording in a tile.

    A time-limited tile has an absolute deadline visit_s + busy_extra_s.  A
    candidate started too late would only record a few seconds before that
    deadline aborts it (3-14 s clips of a station that should run 30 s).
    """
    remaining = float(visit_s) + max(0.0, float(busy_extra_s)) - float(elapsed_s)
    return remaining + 1e-9 >= max(0.0, float(hold_s)) + max(0.0, float(max_record_s)) + 0.5


def _tile_busy_extra_s(engine) -> float:
    """Extra time a multi-tile visit may stay while candidates/recordings run."""
    try:
        max_record = int(getattr(engine.profile, "max_record_seconds", 0) or 0)
    except Exception:  # noqa: BLE001
        max_record = 0
    if max_record <= 0:
        try:
            max_record = int(getattr(config, "MAX_RECORD_SECONDS", 300) or 300)
        except Exception:  # noqa: BLE001
            max_record = 300
    return max(TILE_BUSY_EXTRA_S, float(max_record) + TILE_BUSY_MARGIN_S)


def visit_expired(
    elapsed_s: float,
    visit_s: float,
    busy_extra_s: float,
    recording_active: bool,
) -> bool:
    """Whether a time-limited tile visit is over.

    Only a confirmed recording extends a visit (``busy_extra_s`` covers the
    longest allowed recording). Pending candidates never hold the tile: when
    the visit time is up and only candidates remain, the tile is abandoned so
    the sweep moves on to the next tile/band.
    """
    return elapsed_s >= visit_s and (
        not recording_active or elapsed_s >= visit_s + max(0.0, busy_extra_s)
    )


def _round_away(value: float) -> int:
    """Round half away from zero (same as Rust f64::round)."""
    return int(math.floor(value + 0.5)) if value >= 0.0 else int(math.ceil(value - 0.5))


def _wideband_rtltcp(device: object) -> RtltcpDevice | None:
    """Only receivers that can hand the scanner a shared raw IQ block.

    RTL-SDR streams cu8 blocks from rtl_tcp.  Fobos SDR (16-bit IQ counts
    attached as ``AudioChunk.raw_iq`` while its compute mode is "spectrum"),
    HackRF One, SDRplay RSP and USRP B200 (normalized complex IQ attached as
    ``raw_iq`` in wideband mode) are also supported.
    """
    info = getattr(device, "info", None)
    driver = str(getattr(info, "driver", "") or "").strip().lower()
    if driver == "mock":
        return device if callable(getattr(device, "set_wideband_iq_enabled", None)) else None
    if not isinstance(device, RtltcpDevice):
        return None
    return device if driver in ("rtltcp", "rtlsdr", "fobos", "hackrf", "sdrplay", "b200") else None


_WIDEBAND_DRIVERS = ("rtltcp", "rtlsdr", "fobos", "hackrf", "sdrplay", "mock", "b200")
# Maximum frequency span covered by one tuner tile.  Fobos (and similar
# receivers) roll off well inside the digital sample-rate span: at 50 MS/s a
# signal 13.6 MHz from the tuning centre is ~24 dB weaker and 18.6 MHz away
# is gone, so tiles wider than 16.8 MHz silently lose stations near their
# edges (e.g. 90.4 MHz in an 88-150 MHz scan).  16.8 MHz is the width that
# worked reliably at 20 MS/s (84 % of 20 MHz).
WIDEBAND_MAX_TILE_HZ = 16_800_000.0


def tile_width_for(span_hz: float, percent: float) -> float:
    """Tile width (Hz) for a receiver span and a tile-percent setting.

    percent = 0 keeps the legacy rule (84 % of span capped at 16.8 MHz).
    percent in 5..100 uses that share of the current span, e.g. 84 % of a
    50 MHz span = 42 MHz tile, 84 % of a 20 MHz span = 16.8 MHz tile.
    """
    span = max(0.0, float(span_hz or 0.0))
    try:
        pct = float(percent)
    except (TypeError, ValueError):
        pct = 0.0
    if math.isfinite(pct) and pct >= 5.0:
        return max(200_000.0, span * (min(100.0, pct) / 100.0))
    return max(200_000.0, min(span * 0.84, WIDEBAND_MAX_TILE_HZ))


def tile_width_hz(span_hz: float) -> float:
    """Tile width currently configured (reads wideband_tile_percent live)."""
    return tile_width_for(
        span_hz, float(getattr(config, "WIDEBAND_TILE_PERCENT", 0.0) or 0.0)
    )


def wideband_slots(device: object) -> list[tuple[object | None, RtltcpDevice]]:
    """All connected wideband-capable receivers of a device, widest first."""
    if isinstance(device, MultiDevice):
        active = getattr(device, "_scan_active", None)
        items: list[tuple[object, RtltcpDevice]] = []
        for slot in device.slots:
            if not slot.connected or slot.role == "uvd":
                continue
            src = _wideband_rtltcp(slot.device)
            if src is not None:
                items.append((slot, src))
        items.sort(
            key=lambda item: (
                -int(getattr(item[1], "sample_rate", 0) or 0),
                0 if item[0] is active else 1,
                device.slots.index(item[0]),
            )
        )
        return items
    if isinstance(device, MultiScanSlotView):
        src = _wideband_rtltcp(device.raw_device)
        return [(getattr(device, "_slot", None), src)] if src is not None else []
    src = _wideband_rtltcp(device)
    return [(None, src)] if src is not None else []


def wideband_source(engine) -> RtltcpDevice | None:
    """Return the raw-IQ device feeding the wideband scanner."""
    slots = wideband_slots(engine.device)
    return slots[0][1] if slots else None


def slot_view(device: object, slot: object) -> MultiScanSlotView | None:
    """Create a scan view for one slot of a MultiDevice receiver set."""
    if isinstance(device, MultiDevice) and slot is not None:
        return MultiScanSlotView(device, slot)
    return None


def plan_slot_shards(
    plan: list[tuple[int, str, str | None]],
    slot_spans: list[int],
    max_channels: int,
) -> list[list[tuple[int, str, str | None]]]:
    """Split a profile plan into wideband shards, one per available dongle.

    Groups are formed with the widest receiver's span (so every group fits
    at least that receiver) and then assigned whole to the least-loaded
    receiver whose span can cover the group.  Keeping groups intact preserves
    multi-channel recording; different groups run on different dongles at the
    same time.
    """
    count = len(slot_spans)
    if count <= 0:
        return []
    shards: list[list[tuple[int, str, str | None]]] = [[] for _ in range(count)]
    if not plan:
        return shards
    # The receiver's analog passband is much narrower than its digital span:
    # on the Fobos at 50 MS/s a station 13.6 MHz away from the centre is
    # already ~24 dB weaker (90.4 MHz while centred at 104 MHz) and at
    # 18.6 MHz it disappears entirely, while +-8.4 MHz stays intact (the same
    # 16.8 MHz tile width that works at 20 MS/s).  Cap the tile width so no
    # scanned channel sits in the roll-off region.
    usable = [tile_width_hz(float(span)) for span in slot_spans]
    widest = max(float(span) for span in slot_spans)
    groups = group_plan(plan, max_channels, int(round(widest)))
    loads = [0] * count
    for group in groups:
        freqs = [int(item[0]) for item in group]
        group_span = max(freqs) - min(freqs)
        eligible = [i for i, limit in enumerate(usable) if group_span <= limit]
        if not eligible:
            eligible = [max(range(count), key=lambda i: slot_spans[i])]
        target = min(eligible, key=lambda i: (loads[i], len(shards[i]), i))
        shards[target].extend(group)
        loads[target] += len(group)
    return shards


def wideband_span_hz(source: RtltcpDevice, engine) -> int:
    try:
        rate = int(getattr(source, "sample_rate", 0) or 0)
    except (TypeError, ValueError):
        rate = 0
    if rate <= 0:
        rate = int(getattr(engine.device.info, "sample_rate", 0) or 2_400_000)
    return max(240_000, rate)


class WidebandGroup:
    """One receiver tuning tile with one batch of virtual channels."""

    __slots__ = ("center_hz", "items")

    def __init__(
        self,
        center_hz: int,
        items: list[tuple[int, str, str | None]],
    ) -> None:
        self.center_hz = int(center_hz)
        self.items = items


class BandSearchTile:
    """One full-span ``band_search`` pass for a configured frequency entry."""

    __slots__ = ("freq", "mode", "name")

    def __init__(self, freq: int, mode: str = "nfm", name: str | None = None) -> None:
        self.freq = int(freq)
        self.mode = str(mode or "nfm")
        self.name = name


def tile_groups(
    plan: list[tuple[int, str, str | None]],
    max_channels: int,
    span_hz: int,
) -> list[WidebandGroup]:
    """Tile the plan by wideband tile width, then batch channels per tile.

    Frequencies are sorted and covered by contiguous tiles up to the
    configured tile width (``wideband_tile_percent``; 0 = legacy rule 84 %
    of the receiver span capped at ``WIDEBAND_MAX_TILE_HZ`` = 16.8 MHz, the
    real analog passband rolls off far earlier than a 50 MS/s digital span).
    Every tile is tuned once at the centre of its actual frequencies; all
    profile channels falling into that tile are served from the same
    wideband capture, split into batches of at most ``max_channels`` virtual
    VFOs (same tuning centre for every batch).  Plan order is preserved
    inside each batch.  Digital entries stay single sequential channels.
    """
    limit = max(1, int(max_channels))
    usable = tile_width_hz(float(span_hz))
    indexed = sorted(
        enumerate(plan),
        key=lambda pair: (int(pair[1][0]), pair[0]),
    )
    groups: list[WidebandGroup] = []
    tile_items: list[tuple[int, tuple[int, str, str | None]]] = []
    tile_start = 0

    def flush() -> None:
        nonlocal tile_items
        if not tile_items:
            return
        freqs = [int(item[0]) for _idx, item in tile_items]
        center = int(round((min(freqs) + max(freqs)) / 2.0))
        ordered = sorted(tile_items, key=lambda pair: pair[0])
        for offset in range(0, len(ordered), limit):
            batch = [item for _idx, item in ordered[offset:offset + limit]]
            groups.append(WidebandGroup(center, batch))
        tile_items = []

    for idx, item in indexed:
        freq = int(item[0])
        mode = str(item[1] or "nfm")
        if mode in DIGITAL_MODES or limit <= 1:
            flush()
            groups.append(WidebandGroup(freq, [item]))
            continue
        if tile_items and freq - tile_start > usable:
            flush()
        if not tile_items:
            tile_start = freq
        tile_items.append((idx, item))
    flush()
    return groups


def group_plan(
    plan: list[tuple[int, str, str | None]],
    max_channels: int,
    span_hz: int,
) -> list[list[tuple[int, str, str | None]]]:
    """Backward-compatible list-of-items view of :func:`tile_groups`."""
    return [group.items for group in tile_groups(plan, max_channels, span_hz)]


def set_spectrum_only(engine, active: bool, transport=None) -> None:
    target = transport if transport is not None else engine.device
    setter = getattr(target, "set_scan_spectrum_only", None)
    if callable(setter):
        setter(bool(active))
        return
    dev = engine.device
    if isinstance(dev, MultiDevice):
        dev.set_scan_spectrum_only(bool(active))
    elif isinstance(dev, RtltcpDevice):
        dev.set_compute_mode("spectrum" if active else "full")


class WidebandChannel:
    """One virtual VFO with independent demod state and recording state."""

    def __init__(
        self,
        engine,
        freq: int,
        mode: str,
        name: str | None,
        center: int,
        sample_rate: int,
        iq_scale: float = 1.0,
    ) -> None:
        self.engine = engine
        self.freq = int(freq)
        self.mode = str(mode or "nfm")
        self.name = name
        self.state = "idle"
        # Once a channel has either rejected its noise candidate or finished
        # its recording, let the scanner move on to the next batch/tile.
        # Otherwise an always-on station (e.g. a broadcast FM carrier) would
        # immediately start a new recording for the same batch forever and
        # starve every following batch/tile of the sweep.  Like the
        # sequential scanner, this frequency is tried again on the next pass.
        self._visit_done = False
        self.created_at = time.monotonic()
        self.noise_floor: float | None = None
        self.peak = -120.0
        self.snr = 0.0
        # Spectral selection SNR that picked this channel (visible peak
        # height on the displayed panorama, dB over the 0-dB noise baseline).
        # None when created without a spectral prefilter (non-peak batches).
        self.spectral_snr: float | None = None
        # Number of demodulated IQ blocks fed through process().
        self.blocks_seen = 0
        self.last_signal_at: float | None = None
        self.last_active = 0.0
        self.started_candidate_at = 0.0
        self.candidate_total = 0
        self.candidate_eval = 0
        self.candidate_signal = 0
        self.candidate_noise = 0
        self.candidate_eval_s = 0.0
        self.candidate_signal_s = 0.0
        self.candidate_tone_s = 0.0
        self.initial_tone = False
        # Diagnostics for the live scanner UI/log: last gate verdict and the
        # reason a candidate was rejected (None while it is still active).
        self.last_gate_kind = ""
        self.reject_reason: str | None = None
        self.candidate_snr_sum = 0.0
        self.candidate_snr_blocks = 0
        # Leading-silence trimming (toggle: record_filter.trim_lead).
        self.trim_lead_bytes = 0
        self._written_bytes = 0
        self._first_signal_offset: int | None = None
        self._gate = analysis.AudioWindow(filter_getter=self._gate_filter)
        self.recent: deque[bool] = deque(maxlen=16)
        self.wav: WavWriter | None = None
        self.path = None
        self.info: RecordingInfo | None = None
        self.rec_id = ""

        clone = RtltcpDevice("", 0, dev_id=f"wb-{freq}", sample_rate=int(sample_rate))
        clone._mode = self.mode
        clone._compute_mode = "full"
        # Fobos raw blocks are 16-bit counts (+-8192); RTL cu8 blocks are +-1.
        clone._input_iq_scale = float(iq_scale or 1.0)
        bandwidth = engine._mode_bandwidth_hz(self.mode)
        with contextlib.suppress(Exception):
            clone.set_bandwidth(int(bandwidth))
        if not clone.bandwidth_hz:
            clone.bandwidth_hz = int(bandwidth)
        clone.filter_window = engine.filter_window
        clone.filter_order = engine.filter_order
        # The voice/noise gate must always analyse band-limited audio, even if
        # the user turned the live audio filter toggle off.  Unfiltered wideband
        # hiss makes every weak signal look like noise.
        clone.filter_audio = True
        clone._offset_hz = float(self.freq - int(center))
        clone._iq_tail = np.zeros(0, dtype=np.complex64)
        clone._decim_tail = np.zeros(0, dtype=np.complex64)
        clone._audio_tail = np.zeros(0, dtype=np.float32)
        clone._base_tail = np.zeros(0, dtype=np.float32)
        clone._mix_phase = 0.0
        clone._deemph = 0.0
        self.clone = clone

    def _gate_filter(self) -> dict:
        base = config.record_filter()
        try:
            return analysis.effective_record_filter(base, self.mode, self.snr)
        except Exception:  # noqa: BLE001
            return base

    # ------------------------------------------------------------------
    def _update_floor(self, main_chunk: AudioChunk, result: AudioChunk) -> None:
        target: float | None = None
        if main_chunk.noise_db is not None and math.isfinite(float(main_chunk.noise_db)):
            try:
                ref_bw = float(
                    self.engine._mode_bandwidth_hz(self.engine.current_mode)
                    or 12_500
                )
                chan_bw = float(self.clone._effective_bandwidth() or 12_500)
                target = float(main_chunk.noise_db) + 10.0 * math.log10(
                    max(1.0, chan_bw) / max(1.0, ref_bw)
                )
            except Exception:  # noqa: BLE001
                target = None
        if target is not None:
            target = max(-130.0, min(-20.0, target))
            if self.noise_floor is None:
                self.noise_floor = target
            else:
                self.noise_floor = self.noise_floor * 0.88 + target * 0.12
            self.noise_floor = max(-130.0, min(-20.0, self.noise_floor))
            return
        rssi = float(result.rssi)
        if self.noise_floor is None:
            self.noise_floor = max(-130.0, min(-20.0, rssi))
        elif rssi < self.noise_floor:
            self.noise_floor = self.noise_floor * 0.5 + rssi * 0.5
        elif rssi - self.noise_floor <= 3.0:
            self.noise_floor += 0.02
        self.noise_floor = max(-130.0, min(-20.0, self.noise_floor))

    def _reset_trim_state(self) -> None:
        self.trim_lead_bytes = 0
        self._written_bytes = 0
        self._first_signal_offset = None

    def _close_candidate(self, delete: bool) -> None:
        wav, path = self.wav, self.path
        self.wav = None
        self.path = None
        self.info = None
        self.rec_id = ""
        self.peak = -120.0
        self.snr = 0.0
        self.recent.clear()
        self._reset_trim_state()
        if wav is not None:
            with contextlib.suppress(Exception):
                wav.close()
        if delete and path is not None:
            with contextlib.suppress(Exception):
                path.unlink(missing_ok=True)

    async def _finish_recording(self) -> None:
        wav, info, path = self.wav, self.info, self.path
        rec_id = self.rec_id
        self.wav = None
        self.info = None
        self.path = None
        self.rec_id = ""
        self.state = "idle"
        self.peak = -120.0
        self.snr = 0.0
        self.recent.clear()
        if wav is None or info is None or path is None:
            return
        size = wav.close()
        skip = int(self.trim_lead_bytes)
        self._reset_trim_state()
        if skip > 0 and size > skip:
            skip -= skip % 2
            if skip > 0:
                try:
                    raw = path.read_bytes()
                    if len(raw) >= 44 + skip + 2:
                        data = raw[44 + skip:]
                        data = data[: len(data) - (len(data) % 2)]
                        path.write_bytes(
                            wav_header(config.AUDIO_SR, 1, 16, len(data)) + data
                        )
                        size = len(data)
                except Exception:  # noqa: BLE001
                    log.exception("wideband: cannot trim leading silence")
        info.ended_at = datetime.now(timezone.utc)
        info.duration_ms = int(size / 2 / config.AUDIO_SR * 1000)
        info.size_bytes = size + 44
        if info.duration_ms < self.engine.profile.min_signal_ms:
            log.info(
                "wideband %.4f MHz: discarded short recording (%d ms)",
                self.freq / 1e6, info.duration_ms,
            )
            with contextlib.suppress(Exception):
                path.unlink(missing_ok=True)
            await self.engine.publish_json({"type": "signal_discard", "rec_id": rec_id})
        else:
            log.info(
                "wideband %.4f MHz: saved %s (%d ms, snr %.1f dB)",
                self.freq / 1e6, self.mode, info.duration_ms, info.peak_snr,
            )
            self.engine.storage.add(info)
            await self.engine.publish_json(
                {"type": "signal_end", "recording": public_recording(info)}
            )

    async def abort(self) -> None:
        if self.state == "candidate":
            self._close_candidate(delete=True)
            self.state = "idle"
        elif self.state == "recording":
            await self._finish_recording()

    async def process(self, main_chunk: AudioChunk, result: AudioChunk, now: float) -> None:
        pcm = result.pcm
        if not pcm or self._visit_done:
            return
        self.blocks_seen += 1
        ignored_check = getattr(self.engine, "is_ignored_freq", None)
        if callable(ignored_check) and ignored_check(self.freq):
            # Keep the channel in the wideband tile (frequency still scanned
            # and visible), but never start/extend a recording for it.
            if self.state != "idle":
                await self.abort()
            return
        self._update_floor(main_chunk, result)
        floor = float(self.noise_floor if self.noise_floor is not None else result.rssi)
        snr = max(0.0, float(result.rssi) - floor)
        self.snr = snr
        self.peak = max(self.peak, float(result.rssi))
        kind = "voice"
        if config.NOISE_GATE:
            try:
                kind = self._gate.push(pcm)
            except Exception:  # noqa: BLE001
                kind = "noise"
        self.last_gate_kind = kind
        signal_kind = kind in ("voice", "tone")
        # Live threshold re-check: a raised squelch immediately drops a
        # candidate whose spectral selection SNR no longer clears it.
        # Recordings that already started finish normally.
        profile = self.engine.profile
        if (
            self.state == "candidate"
            and self.spectral_snr is not None
            and math.isfinite(self.spectral_snr)
            and float(profile.squelch_db) > self.spectral_snr
        ):
            self._close_candidate(delete=True)
            self.state = "idle"
            self._visit_done = True
            return
        signal_ok = snr >= profile.squelch_db and (
            not config.NOISE_GATE or signal_kind
        )
        hold_threshold = max(0.0, float(profile.squelch_db) - RECORD_HOLD_HYSTERESIS_DB)
        record_ok = snr >= hold_threshold
        rf = config.record_filter() if config.NOISE_GATE else None

        if self.state == "idle":
            if snr < self.engine.profile.squelch_db:
                return
            # Start an optimistic candidate recording; it is only announced
            # and stored if voice/Morse is confirmed during ~0.3 s.
            rec_id = uuid.uuid4().hex[:16]
            started = datetime.now(timezone.utc)
            path = self.engine._path_for(started, rec_id, self.freq, self.name)
            wav = WavWriter(path, sample_rate=config.AUDIO_SR)
            info = RecordingInfo(
                id=rec_id,
                sdr=self.engine.device.info.id,
                freq=self.freq,
                mode=self.mode,
                name=self.name,
                started_at=started,
                peak_snr=round(max(0.0, self.peak - floor), 1),
                rssi=round(self.peak, 1),
                sample_rate=config.AUDIO_SR,
                path=str(path),
                wideband=True,
            )
            self._reset_trim_state()
            if signal_ok:
                self._first_signal_offset = 0
            wav.write(pcm)
            self._written_bytes = len(pcm)
            self.wav = wav
            self.path = path
            self.info = info
            self.rec_id = rec_id
            self.state = "candidate"
            self.reject_reason = None
            self.candidate_snr_sum = float(snr)
            self.candidate_snr_blocks = 1
            self.started_candidate_at = now
            self.candidate_total = 1
            block_s = (len(pcm) / 2.0) / float(config.AUDIO_SR)
            gate_counted = (not config.NOISE_GATE) or self._gate.ready
            self.candidate_eval = 1 if gate_counted else 0
            self.candidate_signal = 1 if signal_ok else 0
            self.candidate_eval_s = block_s if gate_counted else 0.0
            self.candidate_signal_s = block_s if (gate_counted and signal_ok) else 0.0
            self.candidate_tone_s = block_s if (gate_counted and kind == "tone") else 0.0
            self.candidate_noise = 1 if kind == "noise" else 0
            self.initial_tone = kind == "tone"
            self.last_signal_at = now if signal_ok else None
            self.recent = deque([signal_ok], maxlen=16)
            return

        if self.state == "candidate":
            if self.wav is None or self.info is None:
                self.state = "idle"
                return
            if signal_ok and self._first_signal_offset is None:
                self._first_signal_offset = self._written_bytes
            self.wav.write(pcm)
            self._written_bytes += len(pcm)
            self.candidate_total += 1
            block_s = (len(pcm) / 2.0) / float(config.AUDIO_SR)
            if not config.NOISE_GATE or self._gate.ready:
                self.candidate_eval += 1
                self.candidate_eval_s += block_s
                if signal_ok:
                    self.candidate_signal_s += block_s
                if kind == "tone":
                    self.candidate_tone_s += block_s
                self.recent.append(signal_ok)
            if signal_ok:
                self.candidate_signal += 1
                self.last_signal_at = now
            if kind == "noise":
                self.candidate_noise += 1
            self.candidate_snr_sum += float(snr)
            self.candidate_snr_blocks += 1
            avg_snr = (
                self.candidate_snr_sum / self.candidate_snr_blocks
                if self.candidate_snr_blocks > 0 else 0.0
            )
            elapsed = now - self.started_candidate_at
            if elapsed < CANDIDATE_CONFIRM_S:
                return
            accept = True
            reject_reason = ""
            # Noise peaks admitted by a low squelch quickly lose channel SNR;
            # drop them before the full voice-evidence window expires so they
            # stop occupying channel slots.  A genuinely weak station (e.g.
            # 8 dB with squelch 5) stays far above this floor.
            # Absolute 2.5 dB floor: noise peaks admitted by a very low
            # squelch average ~1 dB channel SNR even when their spectral peak
            # looks tall; real 8 dB stations stay safely above this.
            min_cand_snr = max(2.5, float(profile.squelch_db) * 0.65)
            if (
                self.candidate_eval_s >= 0.30
                and self.candidate_snr_blocks >= 3
                and avg_snr < min_cand_snr
            ):
                accept = False
                reject_reason = "low_snr"
            elif rf is not None:
                # Confirm as soon as enough gate-evaluated audio has accumulated
                # and the signal share over the candidate window (time-weighted)
                # reaches confirm_percent.  If the first 0.6 s are a silent WAV
                # intro, keep observing up to the voice/weak hold window
                # (>= 0.6 s, ~1.3-1.8 s of *audio*, not wall time) before a
                # negative verdict; slow sources (50 MHz mock) need much more
                # wall time for the same amount of audio.
                pct = float(rf.get("confirm_percent", 33))
                evidence_ok = (
                    self.candidate_eval_s >= CANDIDATE_EVIDENCE_S
                    or self.candidate_tone_s >= CANDIDATE_TONE_EVIDENCE_S
                )
                share_ok = (
                    evidence_ok
                    and self.candidate_signal_s > 0.0
                    and self.candidate_signal_s * 100.0
                    >= self.candidate_eval_s * pct
                )
                accept = share_ok
                wait_s = (
                    float(rf.get("weak_wait_ms", 1300.0)) / 1000.0
                    if rf.get("weak_enabled", True) else 0.0
                )
                voice_wait_s = (
                    float(rf.get("voice_window_ms", 320.0)) / 1000.0 + 0.5
                    if rf.get("voice_enabled", True) else 0.0
                )
                hold_s = max(
                    CANDIDATE_CONFIRM_S,
                    wait_s,
                    voice_wait_s,
                    CANDIDATE_EVIDENCE_S + 0.15,
                )
                window_s = max(CANDIDATE_EVIDENCE_S, hold_s)
                hard_wall_s = max(10.0, window_s * 25.0)
                if not accept:
                    if self.candidate_eval_s < window_s and elapsed < hard_wall_s:
                        return
                    if elapsed >= hard_wall_s and self.candidate_eval_s < window_s:
                        reject_reason = "timeout"
                    elif self.candidate_signal_s <= 0.0:
                        reject_reason = "no_voice_share"
                    else:
                        reject_reason = "low_voice_share"
            if not accept:
                self.reject_reason = reject_reason or "rejected"
                share = (
                    100.0 * self.candidate_signal_s / self.candidate_eval_s
                    if self.candidate_eval_s > 0.0 else 0.0
                )
                log.info(
                    "wideband %.4f MHz %s: rejected (%s, snr %.1f dB avg %.1f dB, "
                    "kind=%s, voice %.2f/%.2fs = %.0f%%, %d/%d blocks)",
                    self.freq / 1e6, self.mode, reject_reason or "rejected",
                    self.snr, avg_snr, self.last_gate_kind,
                    self.candidate_signal_s, self.candidate_eval_s, share,
                    self.candidate_signal, self.candidate_total,
                )
                self._close_candidate(delete=True)
                self.state = "idle"
                self._visit_done = True
                return
            info = self.info
            info.peak_snr = round(max(0.0, self.peak - floor), 1)
            info.rssi = round(self.peak, 1)
            trim_enabled = bool(
                (rf if rf is not None else config.record_filter()).get("trim_lead", True)
            )
            self.trim_lead_bytes = (
                int(self._first_signal_offset or 0) if trim_enabled else 0
            )
            self.state = "recording"
            self.last_active = now if record_ok else self.started_candidate_at
            self.recent = deque([bool(record_ok)], maxlen=16)
            log.info(
                "wideband %.4f MHz: signal_start %s (%s, snr %.1f dB)",
                self.freq / 1e6, self.mode, kind, info.peak_snr,
            )
            await self.engine.publish_json(
                {"type": "signal_start", "recording": public_recording(info)}
            )
            return

        if self.state == "recording":
            if self.wav is None or self.info is None:
                self.state = "idle"
                return
            self.wav.write(pcm)
            # Keep recording on energy/SNR, not on the start classifier:
            # a station that keeps playing must not be split into short files
            # just because a few seconds of its audio look noise-like.
            self.recent.append(record_ok)
            pct = int(rf.get("confirm_percent", 33)) if rf is not None else 33
            needed = max(1, int(len(self.recent) * pct / 100.0))
            if record_ok and sum(self.recent) >= needed:
                self.last_active = now
            profile = self.engine.profile
            max_bytes = (
                profile.max_record_seconds or config.MAX_RECORD_SECONDS
            ) * config.AUDIO_SR * 2
            if (now - self.last_active) * 1000.0 >= profile.hang_ms:
                await self._finish_recording()
                self._visit_done = True
            elif self.wav.data_bytes >= max_bytes:
                await self._finish_recording()
                self._visit_done = True


def spectrum_byte_to_db(byte: int) -> float:
    """Decode one displayed panorama byte to dB above the 0-dB noise baseline.

    Inverse of the tuner encoding
    ``byte = ((rel_db - SPECTRUM_LO_DB) / (SPECTRUM_HI_DB - SPECTRUM_LO_DB)) * 255``
    used for the ``spectrum`` event the waterfall/spectrum plot draws.
    """
    return SPECTRUM_LO_DB + float(byte) * (SPECTRUM_HI_DB - SPECTRUM_LO_DB) / 255.0


def display_channel_half_bins(bw_hz: float, span_hz: float, bins: int) -> int:
    """Half-width (in display bins) of the window whose tallest visible bin
    represents a channel of bandwidth ``bw_hz`` on a panorama of ``bins`` bins
    over ``span_hz``.  At least one bin on each side so a narrow signal that
    falls between two display bins (or is smeared by the window main lobe) is
    still measured at the height actually plotted."""
    if bins <= 0 or not (span_hz > 0.0):
        return 0
    bw = float(bw_hz) if math.isfinite(float(bw_hz)) and bw_hz > 0.0 else 0.0
    bw_bins = bw / span_hz * bins
    return max(1, _round_away(bw_bins / 2.0))


def display_bin_for_hz(
    center_hz: int, span_hz: float, bins: int, freq_hz: float
) -> int | None:
    """Nearest display bin index for an absolute frequency (bin ``bins/2`` is
    the LO center, matching the fftshift'ed PSD the tuners encode)."""
    if bins <= 0 or not (span_hz > 0.0) or not math.isfinite(freq_hz):
        return None
    offset = float(freq_hz) - float(center_hz)
    if offset <= -span_hz / 2.0 or offset >= span_hz / 2.0:
        return None
    idx = int(round(offset / span_hz * bins)) + bins // 2
    if idx < 0 or idx >= bins:
        return None
    return idx


def _displayed_channel_peak_info(
    spectrum: bytes | bytearray | memoryview,
    center_hz: int,
    span_hz: float,
    freq_hz: float,
    bw_hz: float,
) -> tuple[float, int, float] | None:
    """Visible peak inside the channel window: ``(height_db, nearest_bin,
    peak_centre_bin)``.  The peak centre is the midpoint of the contiguous
    run of tallest bins around the window maximum (so saturated/wide peaks
    map to their centre instead of an edge)."""
    n = len(spectrum)
    idx = display_bin_for_hz(center_hz, span_hz, n, float(freq_hz))
    if idx is None:
        return None
    half = display_channel_half_bins(bw_hz, span_hz, n)
    lo = max(0, idx - half)
    hi = min(n - 1, idx + half)
    if lo > hi:
        return None
    best_val = spectrum[lo]
    first = lo
    last = lo
    for i in range(lo + 1, hi + 1):
        value = spectrum[i]
        if value > best_val:
            best_val = value
            first = i
            last = i
        elif value == best_val and i > last:
            last = i
    run_lo = first
    while run_lo > 0 and spectrum[run_lo - 1] == best_val:
        run_lo -= 1
    run_hi = last
    while run_hi + 1 < n and spectrum[run_hi + 1] == best_val:
        run_hi += 1
    centre_bin = (float(run_lo) + float(run_hi)) / 2.0
    return spectrum_byte_to_db(best_val), idx, centre_bin


def displayed_channel_peak_db(
    spectrum: bytes | bytearray | memoryview,
    center_hz: int,
    span_hz: float,
    freq_hz: int,
    bw_hz: float,
) -> tuple[float, int] | None:
    """Visible peak height (relative dB above the 0-dB noise baseline) of the
    displayed panorama in the bins covering ``freq_hz +/- bw_hz/2`` (at least
    one bin either side).  Returns ``(height_db, nearest_bin_index)``."""
    info = _displayed_channel_peak_info(
        spectrum, center_hz, span_hz, float(freq_hz), float(bw_hz)
    )
    if info is None:
        return None
    return info[0], info[1]


def spectrum_channel_scores(
    spectrum: bytes | bytearray | memoryview,
    center_hz: int,
    span_hz: float,
    items: list[tuple[int, str, str | None, float]],
    threshold_db: float,
) -> list[tuple[float, tuple[int, str, str | None]]]:
    """Spectral prefilter for profile channels, measured on the DISPLAYED
    panorama (``spectrum`` = the exact ``chunk.spectrum`` bytes sent to the
    waterfall/spectrum plot).

    For every item the score is the tallest visible bin in the channel window
    (relative dB above the 0-dB noise baseline), i.e. exactly what the user
    sees as the peak height at that frequency.  Items whose visible peak does
    not reach ``threshold_db`` (``profile.squelch_db``, the threshold line) are
    omitted, so the returned SNR equals the plotted peak height.

    With ``WIDEBAND_NEAREST_PEAK`` enabled, profile frequencies that all see
    the same visible peak plateau are reduced to the one closest to the peak
    centre (instead of the legacy lowest-frequency point at the plateau edge).
    """
    n = len(spectrum)
    if n < 8 or not (span_hz > 0.0) or not items:
        return []
    if bool(getattr(config, "WIDEBAND_NEAREST_PEAK", False)):
        # Cluster profile points by the visible peak they see instead of by
        # the exact quantized peak bin: shifted channel windows can report
        # neighbouring centre bins of the same wide WFM hump, which used to
        # create duplicate candidates (e.g. 90.3 and 90.5 for a 90.4 station).
        clusters: list[tuple[float, float, float, tuple[int, str, str | None]]] = []
        for freq, mode, name, bw_hz in items:
            info = _displayed_channel_peak_info(
                spectrum, center_hz, span_hz, float(freq), float(bw_hz)
            )
            if info is None:
                continue
            height, _idx, centre_bin = info
            if not math.isfinite(height) or height < threshold_db:
                continue
            peak_hz = (
                float(center_hz)
                + (centre_bin - float(n // 2)) * float(span_hz) / float(n)
            )
            dist = abs(float(freq) - peak_hz)
            item = (int(freq), str(mode), name)
            tol = channel_guard_hz(float(bw_hz))
            for index, entry in enumerate(clusters):
                if abs(entry[0] - peak_hz) <= tol:
                    better = dist < entry[1] - 1e-9 or (
                        abs(dist - entry[1]) <= 1e-9 and int(freq) < entry[3][0]
                    )
                    if better:
                        clusters[index] = (entry[0], dist, float(height), item)
                    break
            else:
                clusters.append((peak_hz, dist, float(height), item))
        scored = [(height, item) for _peak, _dist, height, item in clusters]
        scored.sort(key=lambda pair: int(pair[1][0]))
        return scored
    scored: list[tuple[float, tuple[int, str, str | None]]] = []
    for freq, mode, name, bw_hz in items:
        peak = displayed_channel_peak_db(
            spectrum, center_hz, span_hz, int(freq), float(bw_hz)
        )
        if peak is None:
            continue
        height = peak[0]
        if math.isfinite(height) and height >= threshold_db:
            scored.append((height, (int(freq), str(mode), name)))
    scored.sort(key=lambda pair: int(pair[1][0]))
    return scored


# Backward-compatible private alias.
_spectrum_channel_scores = spectrum_channel_scores


def _rank_peak_candidates(
    scored: list[tuple[float, tuple[int, str, str | None]]],
    bw_by_mode: dict[str, float],
) -> list[tuple[float, tuple[int, str, str | None]]]:
    """Local SNR maxima above threshold, strongest first (one per cluster)."""
    if not scored:
        return []

    def _bw(item: tuple[int, str, str | None]) -> float:
        return max(1000.0, float(bw_by_mode.get(str(item[1] or "").lower(), 12_500.0)))

    selected: list[tuple[float, tuple[int, str, str | None]]] = []
    count = len(scored)
    for i, (snr, item) in enumerate(scored):
        freq = int(item[0])
        radius = channel_guard_hz(_bw(item))
        is_peak = True
        j = i - 1
        while j >= 0 and freq - int(scored[j][1][0]) <= radius:
            other = scored[j]
            if other[0] > snr or (
                other[0] == snr and int(other[1][0]) < freq
            ):
                is_peak = False
                break
            j -= 1
        if not is_peak:
            continue
        j = i + 1
        while j < count and int(scored[j][1][0]) - freq <= radius:
            if scored[j][0] > snr:
                is_peak = False
                break
            j += 1
        if is_peak:
            selected.append((float(snr), item))
    selected.sort(key=lambda pair: (-pair[0], int(pair[1][0])))
    return selected


def _pick_peak_candidates(
    scored: list[tuple[float, tuple[int, str, str | None]]],
    bw_by_mode: dict[str, float],
) -> list[tuple[int, str, str | None]]:
    """Keep local SNR maxima above threshold (one peak per signal cluster)."""
    ranked = _rank_peak_candidates(scored, bw_by_mode)
    return [item for _snr, item in sorted(
        ranked, key=lambda pair: int(pair[1][0])
    )]


def _band_search_fft_bins(
    n_samples: int, sample_rate: float, channel_bw_hz: float
) -> int:
    """FFT size for :func:`band_search_peaks` (chosen from channel width)."""
    if (
        n_samples < 256
        or not (sample_rate > 0.0)
        or not math.isfinite(channel_bw_hz)
        or channel_bw_hz <= 0.0
    ):
        return 0
    bw = max(channel_bw_hz, 500.0)
    target_bin = max(400.0, min(8000.0, bw / 8.0))
    wanted = max(256, int(math.ceil(sample_rate / target_bin)))
    nfft = 256
    while nfft < wanted and nfft < 16384:
        nfft <<= 1
    if nfft > n_samples:
        nfft = 1 << max(6, n_samples.bit_length() - 1)
        if nfft > 16384:
            nfft = 16384
        if nfft < 64:
            return 0
    return nfft


def _refine_band_peak(
    clean: np.ndarray,
    coarse_offset_hz: float,
    coarse_bin_hz: float,
    width: int,
    noise_bin: float,
    bin_hz: float,
) -> float:
    """Refine a displayed-panorama peak with the raw-IQ fine PSD.

    The displayed bin only localizes the signal to ``coarse_offset_hz +/-
    coarse_bin_hz/2``, and for a wide signal (WFM hump) the tallest displayed
    bin can sit anywhere inside the hump.  The channel window (``width`` fine
    bins) is therefore slid over ``coarse_offset_hz +/- (coarse_bin_hz/2 +
    channel half-width)`` and placed where it captures the most
    noise-subtracted power; the power centroid inside that window then gives
    the channel frequency.  Returns the offset from the LO in Hz.
    """
    n = len(clean)
    if n <= 0:
        return 0.0
    half = n // 2
    max_idx = n - 1
    width = max(1, min(n, int(width)))
    weights = np.maximum(clean - noise_bin, 0.0)
    prefix = np.empty(n + 1, dtype=np.float64)
    prefix[0] = 0.0
    np.cumsum(weights, out=prefix[1:])
    half_width_hz = width * bin_hz / 2.0
    search_lo = coarse_offset_hz - coarse_bin_hz / 2.0 - half_width_hz
    search_hi = coarse_offset_hz + coarse_bin_hz / 2.0 + half_width_hz
    lo_c = max(0, min(max_idx, _round_away(search_lo / bin_hz) + half))
    hi_c = max(0, min(max_idx, _round_away(search_hi / bin_hz) + half))
    if hi_c < lo_c:
        hi_c = lo_c
    # 1. Place the channel window where it captures the most power near the
    #    displayed peak (centres the window on a wide hump).
    bin_ = float(lo_c)
    best_power = float("-inf")
    for c in range(lo_c, hi_c + 1):
        left = max(0, c - width // 2)
        right = min(n, left + width)
        left = max(0, right - width)
        power = float(prefix[right] - prefix[left])
        if power > best_power:
            best_power = power
            bin_ = float(c)
    # 2. Power centroid of the channel window around the best position.
    for _ in range(2):
        ic = max(0, min(max_idx, _round_away(bin_)))
        left = max(0, ic - width // 2)
        right = min(n, left + width)
        left = max(0, right - width)
        seg = weights[left:right]
        den = float(seg.sum())
        if den <= 0.0:
            break
        idx = np.arange(left, right, dtype=np.float64)
        nxt = float((idx * seg).sum() / den)
        if abs(nxt - bin_) < 0.005:
            bin_ = nxt
            break
        bin_ = nxt
    max_offset = half * bin_hz
    return max(-max_offset, min(max_offset, (bin_ - half) * bin_hz))


def _band_search_fine_psd(iq: np.ndarray, nfft: int) -> tuple[np.ndarray, float] | None:
    """Fine Welch PSD used ONLY to refine the frequency of peaks detected on
    the displayed panorama (location/centroid, never the height or threshold).
    Returns ``(fftshifted_psd, noise_bin)``."""
    n_samples = int(len(iq))
    if nfft < 64 or n_samples < nfft:
        return None
    segments = min(32, n_samples // nfft)
    if segments < 1:
        return None
    data = np.asarray(iq[: segments * nfft], dtype=np.complex64).reshape(
        segments, nfft
    )
    data = data - data.mean(axis=1, keepdims=True)
    window = np.hanning(nfft).astype(np.float32)
    spec = np.fft.fftshift(np.fft.fft(data * window, axis=1), axes=1)
    psd = (
        spec.real * spec.real + spec.imag * spec.imag
    ).mean(axis=0).astype(np.float64)
    p_low = float(np.percentile(psd, 10.0))
    df = max(2.0, 2.0 * segments)
    z_low = -1.2815515655446004  # 10th percentile of N(0, 1)
    base_q = 1.0 - 2.0 / (9.0 * df) + z_low * math.sqrt(2.0 / (9.0 * df))
    q_low = df * base_q * base_q * base_q
    noise_bin = p_low * (df / max(q_low, 1e-9))
    if not math.isfinite(noise_bin) or noise_bin <= 1e-30:
        return None
    return psd, noise_bin


def band_search_peaks(
    iq: np.ndarray,
    spectrum: bytes | bytearray | memoryview,
    center_hz: int,
    sample_rate: float,
    spectrum_span_hz: float,
    channel_bw_hz: float,
    threshold_db: float,
) -> list[tuple[float, int]]:
    """Full-span peak finder used by ``band_search``.

    Peak detection and the reported SNR use the DISPLAYED panorama
    (``spectrum`` = the exact ``chunk.spectrum`` bytes sent to the
    waterfall/spectrum plot): local maxima of the relative-dB bins whose
    visible height reaches ``threshold_db`` above the 0-dB noise baseline.  The
    DC artifact (+/-2 bins) and the outermost bins are ignored.  The raw IQ is
    still used, but only with a finer Welch PSD (``_band_search_fft_bins``) to
    locate the strongest fine bin inside the displayed bin and refine the
    frequency by its channel power centroid, so narrow signals are tuned
    accurately even when the display bin is much wider than the signal.  The
    returned score is re-measured on the displayed panorama at the refined
    frequency (the visible peak height in the channel window).

    Returns ``(visible_peak_db, freq_hz)`` sorted strongest first.
    """
    n = len(spectrum)
    sample_rate = float(sample_rate)
    disp_span = (
        float(spectrum_span_hz)
        if math.isfinite(float(spectrum_span_hz)) and spectrum_span_hz > 0.0
        else sample_rate
    )
    bw_arg = float(channel_bw_hz)
    if (
        n < 8
        or len(iq) < 64
        or not (sample_rate > 0.0)
        or not (disp_span > 0.0)
        or not (bw_arg > 0.0)
    ):
        return []
    disp_bin_hz = disp_span / n
    bw = max(bw_arg, 500.0)
    guard_hz = max(channel_guard_hz(bw), disp_bin_hz)
    dc = n // 2
    edge = 2 if n >= 16 else 1
    # 1. Local maxima on the displayed relative-dB bins.
    coarse: list[tuple[float, int]] = []
    for i in range(edge, n - edge):
        if n >= 16 and abs(i - dc) <= 2:
            continue
        v = int(spectrum[i])
        if v < int(spectrum[i - 1]) or v < int(spectrum[i + 1]):
            continue
        height = spectrum_byte_to_db(v)
        if math.isfinite(height) and height >= threshold_db:
            coarse.append((height, i))
    if not coarse:
        return []
    coarse.sort(key=lambda pair: (-pair[0], pair[1]))

    # Fine PSD for frequency refinement (lazy: only when there is a peak).
    nfft = _band_search_fft_bins(len(iq), sample_rate, bw)
    fine = _band_search_fine_psd(iq, nfft) if nfft >= 64 else None
    fine_bin_hz = sample_rate / nfft if nfft > 0 else 1.0
    fine_width = (
        max(1, min(nfft, int(round(bw / sample_rate * nfft)))) if nfft > 0 else 1
    )

    accepted: list[tuple[float, int]] = []
    for height, bin_index in coarse:
        coarse_offset = (bin_index - dc) * disp_bin_hz
        if fine is not None:
            clean, noise_bin = fine
            offset_hz = _refine_band_peak(
                clean, coarse_offset, disp_bin_hz, fine_width, noise_bin, fine_bin_hz
            )
        else:
            offset_hz = coarse_offset
        freq = float(center_hz) + offset_hz
        if not math.isfinite(freq) or not (100_000.0 <= freq <= 9_000_000_000.0):
            continue
        freq_u = _round_away(freq)
        if any(abs(freq_u - other) <= guard_hz for _s, other in accepted):
            continue
        # Report the height actually visible at the refined frequency.
        cell = displayed_channel_peak_db(
            spectrum, center_hz, disp_span, freq_u, bw
        )
        if cell is None:
            continue
        score = cell[0]
        if not math.isfinite(score) or score < threshold_db:
            continue
        # Report the channel-window peak at the refined frequency (same scale
        # as the plot); never less than the detected local maximum.
        score = max(score, height)
        accepted.append((score, freq_u))
    accepted.sort(key=lambda pair: (-pair[0], pair[1]))
    return accepted


def _set_scan_tile(engine, info: dict) -> None:
    setter = getattr(engine, "set_scan_tile", None)
    if callable(setter):
        setter(info)


def _clear_activity(engine) -> None:
    clearer = getattr(engine, "clear_activity", None)
    if callable(clearer):
        clearer()


def active_channel_infos(channels: list["WidebandChannel"], band_search: bool) -> list[dict]:
    """Snapshot-visible list of virtual channels being verified or recorded.

    Candidates stay hidden until they have demodulated at least one IQ block
    (``blocks_seen > 0``); recordings are always listed.
    """
    out: list[dict] = []
    for channel in channels:
        state = str(getattr(channel, "state", "idle"))
        blocks_seen = int(getattr(channel, "blocks_seen", 0) or 0)
        if not (state == "recording" or (state == "candidate" and blocks_seen > 0)):
            continue
        try:
            snr: float | None = float(getattr(channel, "snr", 0.0))
        except (TypeError, ValueError):
            snr = None
        if snr is not None and not math.isfinite(snr):
            snr = None
        try:
            spectral_raw = getattr(channel, "spectral_snr", None)
            spectral: float | None = (
                float(spectral_raw) if spectral_raw is not None else None
            )
        except (TypeError, ValueError):
            spectral = None
        if spectral is not None and not math.isfinite(spectral):
            spectral = None
        eval_s = float(getattr(channel, "candidate_eval_s", 0.0) or 0.0)
        sig_s = float(getattr(channel, "candidate_signal_s", 0.0) or 0.0)
        gate_kind = str(getattr(channel, "last_gate_kind", "") or "")
        reject_reason = getattr(channel, "reject_reason", None)
        out.append(
            {
                "freq": int(channel.freq),
                "mode": str(channel.mode),
                "name": getattr(channel, "name", None),
                "state": state,
                "snr": round(snr, 1) if snr is not None else None,
                "spectral_snr": round(spectral, 1) if spectral is not None else None,
                "band_search": bool(band_search),
                "kind": "peak" if band_search else "profile",
                "gate_kind": gate_kind,
                "signal_ms": int(round(sig_s * 1000.0)),
                "eval_ms": int(round(eval_s * 1000.0)),
                "share_pct": round(100.0 * sig_s / eval_s, 1) if eval_s > 0.0 else None,
                "reject_reason": str(reject_reason) if reject_reason else None,
            }
        )
    out.sort(key=lambda c: (c["freq"], c["state"] != "recording"))
    return out


async def drop_candidates_below_squelch(
    active: list["WidebandChannel"], squelch_db: float
) -> bool:
    """Abort every candidate (never a recording) whose spectral selection SNR
    is below the current profile squelch.  Candidates are removed from
    ``active`` immediately so they disappear from ``active_channels`` on the
    same tick.  Returns True when at least one candidate was dropped."""
    dropped = False
    for channel in active:
        spectral = getattr(channel, "spectral_snr", None)
        if (
            channel.state == "candidate"
            and spectral is not None
            and math.isfinite(float(spectral))
            and float(squelch_db) > float(spectral)
        ):
            await channel.abort()
            channel._visit_done = True
            dropped = True
    if dropped:
        active[:] = [ch for ch in active if ch.state != "idle"]
    return dropped


async def abort_pending_candidates(active: list["WidebandChannel"]) -> None:
    """Abort every pending candidate (never a recording) and drop it from
    ``active``.  A candidate has not emitted ``signal_start`` yet, so aborting
    it only discards the temporary clip."""
    for channel in active:
        if channel.state == "candidate":
            await channel.abort()
            channel._visit_done = True
    active[:] = [ch for ch in active if ch.state != "idle"]


def _sync_active_channels(engine, channels: list["WidebandChannel"], band_search: bool) -> bool:
    updater = getattr(engine, "update_active_channels", None)
    if not callable(updater):
        return False
    return bool(updater(active_channel_infos(channels, band_search)))


def _activity_emit_due(engine, min_interval: float = 0.15) -> bool:
    checker = getattr(engine, "activity_emit_due", None)
    if callable(checker):
        return bool(checker(min_interval))
    return True


def _candidate_hold_s(rf: dict | None) -> float:
    """How long an unconfirmed candidate may wait for its first verdict."""
    if rf is None:
        return CANDIDATE_CONFIRM_S
    wait_s = (
        float(rf.get("weak_wait_ms", 1300.0)) / 1000.0
        if rf.get("weak_enabled", True) else 0.0
    )
    voice_wait_s = (
        float(rf.get("voice_window_ms", 320.0)) / 1000.0 + 0.5
        if rf.get("voice_enabled", True) else 0.0
    )
    return max(CANDIDATE_CONFIRM_S, wait_s, voice_wait_s, CANDIDATE_EVIDENCE_S + 0.15)


async def _feed_active_channels(
    engine,
    channels: list[WidebandChannel],
    chunk: AudioChunk,
    iq: np.ndarray,
    now: float,
) -> None:
    """Demodulate one shared IQ block for every active virtual channel."""
    if not channels:
        return
    parallel = native_channel_parallel()
    if len(channels) > 1 and parallel:
        results = await asyncio.gather(
            *(
                run_dsp_thread(
                    lambda ch=channel: ch.clone._demod_iq(
                        iq, compute_spectrum=False
                    )
                )
                for channel in channels
            )
        )
    else:
        def _process_channels(target_list=channels):
            return [
                channel.clone._demod_iq(iq, compute_spectrum=False)
                for channel in target_list
            ]

        results = await run_dsp_thread(_process_channels)
    for channel, result in zip(channels, results):
        await channel.process(chunk, result, now)


async def _run_channel_batch(
    engine,
    transport,
    direct_read: bool,
    center: int,
    sample_rate: int,
    iq_scale: float,
    batch: list[tuple[int, str, str | None]],
) -> bool:
    """Demodulate one live batch until all channels are done. Returns interrupted."""
    if not batch:
        return False
    channels = [
        WidebandChannel(engine, freq, mode, name, center, sample_rate, iq_scale)
        for freq, mode, name in batch
    ]
    parallel = native_channel_parallel()
    if parallel:
        # Channel threads already use every core: do not let each of them
        # spawn nested 12-task FIR/decimator chunks on the shared pool.
        for channel in channels:
            channel.clone._dsp_chunk_split = False
    log.debug(
        "wideband %.4f MHz center, span %.2f MHz: %s",
        center / 1e6, sample_rate / 1e6,
        ", ".join(f"{ch.freq / 1e6:.4f} {ch.mode}" for ch in channels),
    )
    dwell_s = max(0.05, config.WIDEBAND_SCAN_DWELL_MS / 1000.0)
    idle_since = time.monotonic()
    idle_blocks = 0
    last_state_emit = 0.0
    interrupted = False
    try:
        while (
            not engine._stop.is_set()
            and engine._manual is None
            and not engine._reload
        ):
            chunk = (
                await engine._read()
                if direct_read
                else await transport.read()
            )
            iq = getattr(chunk, "raw_iq", None)
            if iq is None:
                raw = chunk.iq_cu8
                if not raw:
                    if raw is None:
                        # Block read before the receiver switched to
                        # spectrum/raw mode: skip it and take the next one.
                        continue
                    interrupted = True
                    break
                iq = await run_dsp_thread(lambda payload=raw: parse_cu8_iq(payload))
            if not len(iq):
                continue
            # Channels that already finished this visit (rejected as noise, or
            # a completed recording) need no more demodulation: while one
            # channel keeps recording for up to max_record_seconds, the other
            # batch members must not keep burning CPU in parallel VFO threads.
            targets = [
                channel for channel in channels
                if not (channel.state == "idle" and channel._visit_done)
            ]
            # With the native polyphase decimator (ctypes releases the GIL)
            # separate channel threads truly run on separate CPU cores.  If
            # the native library is unavailable, process channels sequentially
            # in one worker to avoid the Python GIL spin storm.
            if not targets:
                results = []
            elif len(targets) > 1 and parallel:
                results = await asyncio.gather(
                    *(
                        run_dsp_thread(
                            lambda ch=channel: ch.clone._demod_iq(
                                iq, compute_spectrum=False
                            )
                        )
                        for channel in targets
                    )
                )
            else:
                def _process_channels(target_list=targets):
                    return [
                        channel.clone._demod_iq(iq, compute_spectrum=False)
                        for channel in target_list
                    ]

                results = await run_dsp_thread(_process_channels)
            await engine._emit_spectrum(chunk)
            now = time.monotonic()
            for channel, result in zip(targets, results):
                await channel.process(chunk, result, now)

            active_any = any(channel.state != "idle" for channel in channels)
            # Only an accepted signal puts the engine in "recording": an
            # optimistic candidate that is still being evaluated (and will be
            # rejected for static/noise) must not flash a RECORDING state.
            activity_changed = _sync_active_channels(engine, channels, False)
            confirmed_any = any(channel.state == "recording" for channel in channels)
            new_state = "recording" if confirmed_any else "scanning"
            state_changed = new_state != engine.state
            if state_changed:
                engine.state = new_state
            activity_emit = activity_changed and _activity_emit_due(engine)
            if state_changed or activity_emit:
                await engine._emit_state()
                last_state_emit = now
            elif now - last_state_emit >= 0.5:
                await engine._emit_state()
                last_state_emit = now
            if active_any:
                idle_since = now
                idle_blocks = 0
            else:
                idle_blocks += 1
                # Never leave after a single (possibly stale/transitional)
                # block: require at least three clean idle audio blocks AND
                # the configured dwell time before moving to the next batch.
                if idle_blocks >= 3 and now - idle_since >= dwell_s:
                    break
    finally:
        for channel in channels:
            with contextlib.suppress(Exception):
                await channel.abort()
        _sync_active_channels(engine, [], False)
    if interrupted or (
        engine._stop.is_set()
        or engine._manual is not None
        or engine._reload
    ):
        return True
    return False


async def _scan_tile_peak_mode(
    engine,
    transport,
    direct_read: bool,
    center: int,
    sample_rate: int,
    iq_scale: float,
    plan_items: list[tuple[int, str, str | None]],
    *,
    persistent: bool = False,
    visit_seconds: float | None = 1.5,
) -> None:
    """Peak-mode wideband scan with a continuous observation/decide pipeline.

    Every ``observe_s`` the latest DISPLAYED panorama (``chunk.spectrum``, the
    exact bytes sent to the waterfall) is scored: a profile channel is chosen
    only when its visible peak reaches the live squelch line, and its
    ``spectral_snr`` is that visible peak height.  Active candidates and
    recordings keep being fed on every IQ block while the next panorama is
    already being observed.  A time-limited tile visit is extended only by a
    confirmed recording (up to ``_tile_busy_extra_s`` so one transmission is
    written as one continuous file); pending candidates never hold the tile
    and are aborted when the visit expires.  When ``persistent`` is True (the
    whole plan fits one tile) the pipeline runs until the scanner stops.
    """
    unique: list[tuple[int, str, str | None]] = []
    seen: set[tuple[int, str, str | None]] = set()
    for freq, mode, name in sorted(plan_items, key=lambda it: int(it[0])):
        key = (int(freq), str(mode or "nfm"), name)
        if key in seen:
            continue
        seen.add(key)
        unique.append(key)
    if not unique:
        return
    bw_by_mode: dict[str, float] = {}
    for _freq, mode, _name in unique:
        if mode in bw_by_mode:
            continue
        try:
            bw_by_mode[mode] = float(engine._mode_bandwidth_hz(mode) or 12_500.0)
        except Exception:  # noqa: BLE001
            bw_by_mode[mode] = 12_500.0
    prepared = [
        (freq, mode, name, bw_by_mode.get(mode, 12_500.0))
        for freq, mode, name in unique
    ]
    observe_s = max(0.05, float(
        getattr(config, "WIDEBAND_PEAK_OBSERVE_MS", 500) or 500
    ) / 1000.0)
    # The configured "Каналів ШС" limit is honoured for every sample rate;
    # channel batches are not truncated depending on the span.
    max_channels = max(1, int(config.WIDEBAND_SCAN_CHANNELS or 1))
    parallel = native_channel_parallel()
    rf = config.record_filter() if config.NOISE_GATE else None
    idle_timeout_s = _candidate_hold_s(rf) + 0.5
    busy_extra_s = _tile_busy_extra_s(engine)
    active: list[WidebandChannel] = []
    record_cooldown: dict[int, float] = {}
    started = time.monotonic()
    last_observe = float("-inf")
    last_state_emit = 0.0
    # Latest displayed panorama (bytes, span_hz) — exact bytes sent to the
    # waterfall.  Devices may attach a panorama only every N blocks; the last
    # displayed row is reused until a new one arrives, as on the waterfall.
    last_spectrum: tuple[bytes, float] | None = None

    with contextlib.suppress(Exception):
        await engine._emit_state()

    try:
        while (
            not engine._stop.is_set()
            and engine._manual is None
            and not engine._reload
        ):
            # Re-read the live profile squelch every iteration: a raised
            # threshold drops below-threshold candidates right away
            # (recordings keep running), without a profile reload.
            if active:
                await drop_candidates_below_squelch(
                    active, float(engine.profile.squelch_db)
                )
            now = time.monotonic()
            if not persistent and visit_seconds is not None:
                elapsed = now - started
                recording = any(ch.state == "recording" for ch in active)
                if visit_expired(elapsed, visit_seconds, busy_extra_s, recording):
                    await abort_pending_candidates(active)
                    break
            chunk = (
                await engine._read()
                if direct_read
                else await transport.read()
            )
            iq = getattr(chunk, "raw_iq", None)
            if iq is None:
                raw = chunk.iq_cu8
                if not raw:
                    if raw is None:
                        # Block read before the receiver switched to
                        # spectrum/raw mode: skip it and take the next one.
                        continue
                    break
                iq = await run_dsp_thread(lambda payload=raw: parse_cu8_iq(payload))
            if not len(iq):
                continue
            now = time.monotonic()
            raw_spec = getattr(chunk, "spectrum", None)
            if raw_spec:
                spec_span = float(getattr(chunk, "spectrum_span_hz", 0.0) or 0.0)
                if not math.isfinite(spec_span) or spec_span <= 0.0:
                    spec_span = float(sample_rate)
                last_spectrum = (bytes(raw_spec), spec_span)

            # 1. Feed every active candidate/recording channel this block.
            if active:
                states_before = [channel.state for channel in active]
                targets = [
                    channel for channel in active
                    if not (channel.state == "idle" and channel._visit_done)
                ]
                await _feed_active_channels(engine, targets, chunk, iq, now)
                for index, channel in enumerate(active):
                    # Finished recordings AND rejected candidates both cool
                    # down so the same station/static peak is not re-picked on
                    # the very next pass.
                    if states_before[index] != "idle" and channel.state == "idle":
                        record_cooldown[int(channel.freq)] = now + 1.5

            # 2. Waterfall/panorama keeps its cadence.
            await engine._emit_spectrum(chunk)

            # 3. Reap decided channels; an idle channel that never opened a
            #    candidate is dropped after the normal candidate timeout.
            if active:
                active[:] = [
                    channel for channel in active
                    if channel.state != "idle"
                    or (
                        not channel._visit_done
                        and now - channel.created_at < idle_timeout_s
                    )
                ]

            # 4. Engine state reflects accepted recordings only, and publish
            #    the live candidate/recording list (scan_tile overlay).
            activity_changed = _sync_active_channels(engine, active, False)
            confirmed_any = any(channel.state == "recording" for channel in active)
            new_state = "recording" if confirmed_any else "scanning"
            state_changed = new_state != engine.state
            if state_changed:
                engine.state = new_state
            activity_emit = activity_changed and _activity_emit_due(engine)
            if state_changed or activity_emit:
                await engine._emit_state()
                last_state_emit = now
            elif now - last_state_emit >= 0.5:
                await engine._emit_state()
                last_state_emit = now

            # 5. Fresh displayed-panorama scores; fill free channel slots.
            if now - last_observe >= observe_s:
                if last_spectrum is None:
                    # Wait for the first displayed panorama of the tile.
                    continue
                spectrum, span_hz = last_spectrum
                elapsed = now - started
                if not persistent and visit_seconds is not None:
                    # Only start a candidate when a full recording (plus the
                    # confirmation hold) still fits before the tile deadline;
                    # otherwise the tile end would cut it down to a few seconds.
                    hold_s = _candidate_hold_s(rf)
                    max_record_s = _effective_max_record_s(engine)
                    if not recording_fits_visit(
                        elapsed,
                        visit_seconds,
                        busy_extra_s,
                        hold_s,
                        max_record_s,
                    ):
                        continue
                last_observe = now
                free = max_channels - len(active)
                if free <= 0:
                    continue
                # Fresh squelch for this selection pass, never a value
                # captured when the tile started.
                threshold = float(engine.profile.squelch_db)
                scored = spectrum_channel_scores(
                    spectrum, center, span_hz, prepared, threshold
                )
                ranked = _rank_peak_candidates(scored, bw_by_mode)
                added = 0
                disp_bins = max(1, len(spectrum))
                disp_bin_hz = float(span_hz) / float(disp_bins)
                fine_cache: dict[int, tuple[np.ndarray, float] | None] = {}
                if ranked:
                    for snr, item in ranked:
                        if added >= free:
                            break
                        if not math.isfinite(snr) or snr < threshold:
                            continue
                        freq, mode, name = item
                        bw = max(
                            1000.0,
                            float(bw_by_mode.get(str(mode or "").lower(), 12_500.0)),
                        )
                        guard = channel_guard_hz(bw)
                        if record_cooldown.get(int(freq), 0.0) > now:
                            continue
                        cand_freq = int(freq)
                        # Wide spans with few display bins (e.g. 50 MHz / 1024
                        # = 48.8 kHz per bin) cannot localise a narrow channel
                        # to its passband.  Refine the displayed peak on the
                        # raw-IQ fine PSD before demodulating it.
                        if disp_bin_hz > bw * 0.5 and iq is not None:
                            info_pk = _displayed_channel_peak_info(
                                spectrum, center, span_hz, float(freq), bw
                            )
                            if info_pk is not None:
                                nfft = _band_search_fft_bins(
                                    len(iq), float(sample_rate), bw
                                )
                                if nfft >= 64:
                                    if nfft not in fine_cache:
                                        fine_cache[nfft] = _band_search_fine_psd(iq, nfft)
                                    fine = fine_cache[nfft]
                                    if fine is not None:
                                        clean, noise_bin = fine
                                        fine_bin_hz = float(sample_rate) / float(nfft)
                                        width = max(
                                            1,
                                            int(round(bw / float(sample_rate) * nfft)),
                                        )
                                        coarse_offset = (
                                            float(info_pk[2]) - disp_bins / 2.0
                                        ) * disp_bin_hz
                                        refined = _refine_band_peak(
                                            clean, coarse_offset, disp_bin_hz,
                                            width, noise_bin, fine_bin_hz,
                                        )
                                        rf = int(round(float(center) + refined))
                                        if rf > 0 and abs(rf - int(freq)) <= max(disp_bin_hz, bw):
                                            cand_freq = rf
                        if any(
                            abs(int(channel.freq) - cand_freq) < guard
                            for channel in active
                        ):
                            continue
                        channel = WidebandChannel(
                            engine, cand_freq, mode, name,
                            center, sample_rate, iq_scale,
                        )
                        if parallel:
                            channel.clone._dsp_chunk_split = False
                        channel.created_at = time.monotonic()
                        channel.spectral_snr = float(snr)
                        active.append(channel)
                        added += 1
                    log.debug(
                        "wideband peak %.4f MHz: %d peak(s) from %d freq(s), "
                        "spawned %d (active %d/%d): %s",
                        center / 1e6, len(ranked), len(unique),
                        added, len(active), max_channels,
                        ", ".join(
                            f"{channel.freq / 1e6:.4f} {channel.mode}"
                            for channel in active
                        ),
                    )
    finally:
        for channel in active:
            with contextlib.suppress(Exception):
                await channel.abort()
        _sync_active_channels(engine, [], False)


async def _scan_band_search_mode(
    engine,
    transport,
    direct_read: bool,
    center: int,
    sample_rate: int,
    iq_scale: float,
    tile: BandSearchTile,
    *,
    persistent: bool = False,
    visit_seconds: float | None = None,
) -> None:
    """Full-span peak-search loop for one ``band_search`` profile entry.

    Parks the LO on ``tile.freq`` and searches the whole receiver span for
    signals.  Peaks and their heights come from the displayed panorama
    (``chunk.spectrum``); raw IQ only refines each frequency.  Channels share
    the usual candidate -> recording state machine, channel limit, cooldown
    and live squelch re-check.  Only a confirmed recording extends a
    time-limited visit.
    """
    mode = str(tile.mode or "nfm")
    try:
        bw = float(engine._mode_bandwidth_hz(mode) or 12_500.0)
    except Exception:  # noqa: BLE001
        bw = 12_500.0
    bw = max(1000.0, bw)
    guard_hz = channel_guard_hz(bw)
    observe_s = max(0.05, float(
        getattr(config, "WIDEBAND_PEAK_OBSERVE_MS", 500) or 500
    ) / 1000.0)
    max_channels = max(1, int(config.WIDEBAND_SCAN_CHANNELS or 1))
    parallel = native_channel_parallel()
    rf = config.record_filter() if config.NOISE_GATE else None
    idle_timeout_s = _candidate_hold_s(rf) + 0.5
    busy_extra_s = _tile_busy_extra_s(engine)
    # Prefer the transport/source tuning range; fall back to the engine device.
    dev_info = (
        getattr(transport, "info", None)
        or getattr(getattr(engine, "device", None), "info", None)
    )
    min_freq = int(getattr(dev_info, "min_freq", 0) or 0)
    max_freq = int(getattr(dev_info, "max_freq", 0) or 0) or 9_000_000_000
    ignored_check = getattr(engine, "is_ignored_freq", None)
    active: list[WidebandChannel] = []
    record_cooldown: dict[int, float] = {}
    started = time.monotonic()
    last_observe = float("-inf")
    last_state_emit = 0.0
    last_spectrum: tuple[bytes, float] | None = None
    # Discard the first blocks after retuning: they may still carry stale
    # USB/queue samples from before the tune and would map to phantom peaks.
    warmup_blocks = 0

    with contextlib.suppress(Exception):
        await engine._emit_state()

    try:
        while (
            not engine._stop.is_set()
            and engine._manual is None
            and not engine._reload
        ):
            if active:
                await drop_candidates_below_squelch(
                    active, float(engine.profile.squelch_db)
                )
            now = time.monotonic()
            if not persistent and visit_seconds is not None:
                elapsed = now - started
                recording = any(ch.state == "recording" for ch in active)
                if visit_expired(elapsed, visit_seconds, busy_extra_s, recording):
                    await abort_pending_candidates(active)
                    break
            chunk = (
                await engine._read()
                if direct_read
                else await transport.read()
            )
            iq = getattr(chunk, "raw_iq", None)
            if iq is None:
                raw = chunk.iq_cu8
                if not raw:
                    if raw is None:
                        # Block read before the receiver switched to
                        # spectrum/raw mode: skip it and take the next one.
                        continue
                    break
                iq = await run_dsp_thread(lambda payload=raw: parse_cu8_iq(payload))
            if not len(iq):
                continue
            now = time.monotonic()
            raw_spec = getattr(chunk, "spectrum", None)
            if raw_spec:
                spec_span = float(getattr(chunk, "spectrum_span_hz", 0.0) or 0.0)
                if not math.isfinite(spec_span) or spec_span <= 0.0:
                    spec_span = float(sample_rate)
                last_spectrum = (bytes(raw_spec), spec_span)
            if warmup_blocks < 2:
                warmup_blocks += 1
                await engine._emit_spectrum(chunk)
                continue

            # 1. Feed every active candidate/recording channel this block.
            if active:
                states_before = [channel.state for channel in active]
                targets = [
                    channel for channel in active
                    if not (channel.state == "idle" and channel._visit_done)
                ]
                await _feed_active_channels(engine, targets, chunk, iq, now)
                for index, channel in enumerate(active):
                    # Finished recordings and rejected candidates both cool
                    # down so the same station is not re-picked right away.
                    if states_before[index] != "idle" and channel.state == "idle":
                        record_cooldown[int(channel.freq)] = now + 1.5

            # 2. Waterfall/panorama keeps its cadence.
            await engine._emit_spectrum(chunk)

            # 3. Reap decided channels.
            if active:
                active[:] = [
                    channel for channel in active
                    if channel.state != "idle"
                    or (
                        not channel._visit_done
                        and now - channel.created_at < idle_timeout_s
                    )
                ]

            # 4. Engine state reflects accepted recordings only, and publish
            #    the live peak candidate/recording list.
            activity_changed = _sync_active_channels(engine, active, True)
            confirmed_any = any(channel.state == "recording" for channel in active)
            new_state = "recording" if confirmed_any else "scanning"
            state_changed = new_state != engine.state
            if state_changed:
                engine.state = new_state
            activity_emit = activity_changed and _activity_emit_due(engine)
            if state_changed or activity_emit:
                await engine._emit_state()
                last_state_emit = now
            elif now - last_state_emit >= 0.5:
                await engine._emit_state()
                last_state_emit = now

            # 5. Full-span peak search every observe interval; fill free slots.
            if now - last_observe >= observe_s:
                if last_spectrum is None:
                    # Wait for the first displayed panorama of the tile.
                    continue
                spectrum, span_hz = last_spectrum
                elapsed = now - started
                if not persistent and visit_seconds is not None:
                    if not recording_fits_visit(
                        elapsed,
                        visit_seconds,
                        busy_extra_s,
                        _candidate_hold_s(rf),
                        _effective_max_record_s(engine),
                    ):
                        continue
                last_observe = now
                free = max_channels - len(active)
                if free <= 0:
                    continue
                # Fresh squelch for this selection pass; peaks and heights
                # come from the displayed panorama, raw IQ only refines the
                # frequency.
                threshold = float(engine.profile.squelch_db)
                peaks = await run_dsp_thread(
                    lambda data=iq, spec=spectrum, span=span_hz, thr=threshold: band_search_peaks(
                        data, spec, center, float(sample_rate), span, bw, thr
                    )
                )
                added = 0
                for snr, freq in peaks:
                    if added >= free:
                        break
                    if not math.isfinite(snr) or snr < threshold:
                        continue
                    if freq < min_freq or freq > max_freq:
                        continue
                    if callable(ignored_check) and ignored_check(freq):
                        continue
                    if any(
                        until > now and abs(f - int(freq)) <= guard_hz
                        for f, until in record_cooldown.items()
                    ):
                        continue
                    if any(
                        abs(int(channel.freq) - int(freq)) < guard_hz
                        for channel in active
                    ):
                        continue
                    channel = WidebandChannel(
                        engine, int(freq), mode, tile.name,
                        center, sample_rate, iq_scale,
                    )
                    if parallel:
                        channel.clone._dsp_chunk_split = False
                    channel.created_at = time.monotonic()
                    channel.spectral_snr = float(snr)
                    active.append(channel)
                    added += 1
                log.debug(
                    "band search %.4f MHz: %d peak(s), spawned %d (active %d/%d)",
                    center / 1e6, len(peaks), added, len(active), max_channels,
                )
    finally:
        for channel in active:
            with contextlib.suppress(Exception):
                await channel.abort()
        _sync_active_channels(engine, [], True)


async def scan_band_search(
    engine,
    tile: BandSearchTile,
    *,
    persistent: bool = False,
    visit_seconds: float | None = None,
) -> None:
    """Full-span "band search" pass for one configured frequency.

    The receiver is tuned to ``tile.freq`` as LO center with the full current
    receiver span, and any signal found anywhere in +/-span/2 is recorded at
    its actual frequency.  Falls back to a normal single-channel scan when
    no wideband-capable receiver is available.
    """
    mode = str(tile.mode or "nfm")
    source = wideband_source(engine)
    if source is None:
        await engine._channel(int(tile.freq), mode, tile.name)
        return
    dev = engine.device
    transport = dev
    owned_view = None
    if isinstance(dev, MultiDevice):
        slot = next(
            (s for s in dev.slots if s.connected and s.device is source), None
        )
        if slot is None:
            await engine._channel(int(tile.freq), mode, tile.name)
            return
        transport = MultiScanSlotView(dev, slot)
        owned_view = transport
        await transport.open()

    sample_rate = wideband_span_hz(source, engine)
    iq_scale = float(getattr(source, "_input_iq_scale", 1.0) or 1.0)
    center = int(tile.freq)
    dev_info = getattr(source, "info", None)
    min_f = int(getattr(dev_info, "min_freq", 0) or 0)
    max_f = int(getattr(dev_info, "max_freq", 0) or 0)
    if min_f > 0 and max_f >= min_f:
        center = max(min_f, min(max_f, center))
    span_f = float(sample_rate)
    try:
        engine.current_mode = mode
        engine.current_freq = center
        engine.lo_freq = center
        engine._offset_hz = 0
        engine._apply_mode_bandwidth(mode)
        _set_scan_tile(engine, {
            "center_hz": center,
            "span_hz": span_f,
            "low_hz": max(0.0, center - span_f / 2.0),
            "high_hz": center + span_f / 2.0,
            "band_search": True,
            "entry_freq": int(tile.freq),
            "name": tile.name,
            "mode": mode,
        })
        wideband_setter = getattr(source, "set_wideband_iq_enabled", None)
        if callable(wideband_setter):
            wideband_setter(True)
        try:
            await transport.tune(center, mode)
            settle = max(0, int(engine.profile.settle_ms)) / 1000.0
            if settle:
                await asyncio.sleep(settle)
            drain = getattr(transport, "drain", None)
            if callable(drain):
                try:
                    await drain(quiet=0.015, budget=0.08)
                except asyncio.CancelledError:
                    raise
                except Exception:  # noqa: BLE001
                    pass
            else:
                await engine._flush_stale_iq()
            set_spectrum_only(engine, True, transport)
            await _scan_band_search_mode(
                engine, transport, transport is dev, center,
                sample_rate, iq_scale, tile,
                persistent=persistent,
                visit_seconds=visit_seconds,
            )
        finally:
            set_spectrum_only(engine, False, transport)
            if callable(wideband_setter):
                wideband_setter(False)
    finally:
        if owned_view is not None:
            with contextlib.suppress(Exception):
                await owned_view.close()
        _clear_activity(engine)
        if (
            not engine._stop.is_set()
            and engine._manual is None
            and not engine._reload
        ):
            engine.state = "scanning"
            with contextlib.suppress(Exception):
                await engine._emit_state()


async def scan_group(
    engine,
    group: list[tuple[int, str, str | None]],
    *,
    center_hz: int | None = None,
) -> None:
    """Scan one group of profile frequencies sharing the receiver span."""
    if len(group) < 2:
        # Caller handles single entries via the sequential path.
        for item in group:
            await engine._channel(*item)
        return
    await scan_tile(engine, [group], center_hz=center_hz)


async def scan_tile(
    engine,
    batches: list[list[tuple[int, str, str | None]]],
    *,
    center_hz: int | None = None,
    persistent: bool = False,
    visit_seconds: float | None = 1.5,
) -> None:
    """Scan every batch of one tuning tile on a continuous wideband stream.

    All batches share the same receiver centre.  Keeping the tune, the raw-IQ
    mode and the single panorama stream alive across batches avoids the
    settle/drain pause after every few frequencies: without this the waterfall
    stopped for ~0.2 s between batches (visible as periodic stutter) and each
    receiver block was drained away instead of feeding the spectrum.
    """
    flat = [item for batch in batches for item in batch]
    if not flat:
        return
    source = wideband_source(engine)
    if source is None:
        for item in flat:
            await engine._channel(*item)
        return
    dev = engine.device
    transport = dev
    owned_view = None
    if isinstance(dev, MultiDevice):
        slot = next(
            (s for s in dev.slots if s.connected and s.device is source), None
        )
        if slot is None:
            for item in flat:
                await engine._channel(*item)
            return
        transport = MultiScanSlotView(dev, slot)
        owned_view = transport
        await transport.open()

    sample_rate = wideband_span_hz(source, engine)
    iq_scale = float(getattr(source, "_input_iq_scale", 1.0) or 1.0)
    f_min = min(item[0] for item in flat)
    f_max = max(item[0] for item in flat)
    center = (
        int(center_hz)
        if center_hz is not None
        else int(round((f_min + f_max) / 2.0))
    )
    main_mode = str(flat[0][1] or "nfm")

    channels: list[WidebandChannel] = []
    wideband_setter = getattr(source, "set_wideband_iq_enabled", None)
    if callable(wideband_setter):
        wideband_setter(True)
    try:
        engine.current_mode = main_mode
        engine.current_freq = center
        engine.lo_freq = center
        engine._offset_hz = 0
        engine._apply_mode_bandwidth(main_mode)
        await transport.tune(center, main_mode)
        settle = max(0, int(engine.profile.settle_ms)) / 1000.0
        if settle:
            await asyncio.sleep(settle)
        drain = getattr(transport, "drain", None)
        if callable(drain):
            try:
                await drain(quiet=0.015, budget=0.08)
            except asyncio.CancelledError:
                raise
            except Exception:  # noqa: BLE001
                pass
        else:
            await engine._flush_stale_iq()

        set_spectrum_only(engine, True, transport)
        span_f = float(sample_rate)
        # The status band covers exactly the profile frequencies scanned in
        # this tile (min..max), not the full hardware tile window.  The
        # configured ``wideband_tile_percent`` still decides how the profile
        # is grouped into tiles (tile_groups), so shrinking it splits the
        # profile into smaller scanned bands.
        _set_scan_tile(engine, {
            "center_hz": int(center),
            "span_hz": span_f,
            "low_hz": float(f_min),
            "high_hz": float(f_max),
            "band_search": False,
            "entry_freq": None,
            "name": None,
            "mode": main_mode,
        })
        batch_list = [batch for batch in batches if batch]
        direct_read = transport is dev
        if bool(getattr(config, "WIDEBAND_PEAK_SCAN", False)):
            await _scan_tile_peak_mode(
                engine, transport, direct_read, center,
                sample_rate, iq_scale, flat,
                persistent=persistent,
                visit_seconds=visit_seconds,
            )
        else:
            for batch in batch_list:
                if (
                    engine._stop.is_set()
                    or engine._manual is not None
                    or engine._reload
                ):
                    break
                interrupted = await _run_channel_batch(
                    engine, transport, direct_read, center,
                    sample_rate, iq_scale, batch,
                )
                if interrupted:
                    break
    finally:
        for channel in channels:
            with contextlib.suppress(Exception):
                await channel.abort()
        set_spectrum_only(engine, False, transport)
        if callable(wideband_setter):
            wideband_setter(False)
        if owned_view is not None:
            with contextlib.suppress(Exception):
                await owned_view.close()
        _clear_activity(engine)
        if (
            not engine._stop.is_set()
            and engine._manual is None
            and not engine._reload
        ):
            engine.state = "scanning"
            with contextlib.suppress(Exception):
                await engine._emit_state()
