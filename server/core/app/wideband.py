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
from .recorder import WavWriter
from .tuners.base import AudioChunk, DIGITAL_MODES, run_dsp_thread
from .tuners.multi import MultiDevice
from .tuners.rtltcp import RtltcpDevice, parse_cu8_iq

log = logging.getLogger("sdrscan.wideband")


def _wideband_rtltcp(device: object) -> RtltcpDevice | None:
    """Only a real rtl_tcp endpoint stream feeds the wideband prototype.

    HackRF/Fobos/SDRplay also subclass RtltcpDevice to reuse the DSP, but
    their read() paths do not provide cu8 blocks for the virtual channels
    (and have different rates/gain).  Keep them on the normal sequential
    scanner.
    """
    if not isinstance(device, RtltcpDevice):
        return None
    info = getattr(device, "info", None)
    driver = str(getattr(info, "driver", "") or "").strip().lower()
    return device if driver == "rtltcp" else None


def wideband_source(engine) -> RtltcpDevice | None:
    """Return the RtltcpDevice feeding raw IQ if wideband scan can run."""
    dev = engine.device
    if isinstance(dev, MultiDevice):
        connected = [slot for slot in dev.slots if slot.connected]
        if len(connected) != 1:
            return None
        slot = connected[0]
        if slot.role not in ("both", "spectrum", "scan"):
            return None
        return _wideband_rtltcp(slot.device)
    return _wideband_rtltcp(dev)


def wideband_span_hz(source: RtltcpDevice, engine) -> int:
    try:
        rate = int(getattr(source, "sample_rate", 0) or 0)
    except (TypeError, ValueError):
        rate = 0
    if rate <= 0:
        rate = int(getattr(engine.device.info, "sample_rate", 0) or 2_400_000)
    return max(240_000, rate)


def group_plan(
    plan: list[tuple[int, str, str | None]],
    max_channels: int,
    span_hz: int,
) -> list[list[tuple[int, str, str | None]]]:
    """Cluster profile entries that fit into one receiver span.

    Entries are grouped by frequency, not just by adjacent plan order: a
    profile may list 102.5, 130.0, 102.1, 102.9 and all three 102.x channels
    still share one span.  Digital modes stay in their own single-entry groups
    because the prototype wideband path only records analog voice/tone.
    """
    limit = max(1, int(max_channels))
    usable = max(200_000.0, float(span_hz) * 0.84)
    remaining = list(plan)
    groups: list[list[tuple[int, str, str | None]]] = []
    while remaining:
        anchor = remaining.pop(0)
        anchor_freq, anchor_mode, _name = anchor
        if anchor_mode in DIGITAL_MODES or limit <= 1:
            groups.append([anchor])
            continue
        group = [anchor]
        f_min = f_max = int(anchor_freq)
        index = 0
        while index < len(remaining) and len(group) < limit:
            item = remaining[index]
            if item[1] in DIGITAL_MODES:
                index += 1
                continue
            trial_min = min(f_min, int(item[0]))
            trial_max = max(f_max, int(item[0]))
            if trial_max - trial_min <= usable:
                group.append(item)
                remaining.pop(index)
                f_min, f_max = trial_min, trial_max
            else:
                index += 1
        groups.append(group)
    return groups


def set_spectrum_only(engine, active: bool) -> None:
    dev = engine.device
    if isinstance(dev, MultiDevice):
        dev.set_scan_spectrum_only(active)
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
    ) -> None:
        self.engine = engine
        self.freq = int(freq)
        self.mode = str(mode or "nfm")
        self.name = name
        self.state = "idle"
        self.noise_floor: float | None = None
        self.peak = -120.0
        self.snr = 0.0
        self.last_signal_at: float | None = None
        self.last_active = 0.0
        self.started_candidate_at = 0.0
        self.candidate_total = 0
        self.candidate_signal = 0
        self.candidate_noise = 0
        self.initial_tone = False
        self.recent: deque[bool] = deque(maxlen=16)
        self.wav: WavWriter | None = None
        self.path = None
        self.info: RecordingInfo | None = None
        self.rec_id = ""

        clone = RtltcpDevice("", 0, dev_id=f"wb-{freq}", sample_rate=int(sample_rate))
        clone._mode = self.mode
        clone._compute_mode = "full"
        bandwidth = engine._mode_bandwidth_hz(self.mode)
        with contextlib.suppress(Exception):
            clone.set_bandwidth(int(bandwidth))
        if not clone.bandwidth_hz:
            clone.bandwidth_hz = int(bandwidth)
        clone.filter_window = engine.filter_window
        clone.filter_order = engine.filter_order
        clone.filter_audio = engine.filter_audio
        clone._offset_hz = float(self.freq - int(center))
        clone._iq_tail = np.zeros(0, dtype=np.complex64)
        clone._decim_tail = np.zeros(0, dtype=np.complex64)
        clone._audio_tail = np.zeros(0, dtype=np.float32)
        clone._base_tail = np.zeros(0, dtype=np.float32)
        clone._mix_phase = 0.0
        clone._deemph = 0.0
        self.clone = clone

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

    def _close_candidate(self, delete: bool) -> None:
        wav, path = self.wav, self.path
        self.wav = None
        self.path = None
        self.info = None
        self.rec_id = ""
        self.peak = -120.0
        self.snr = 0.0
        self.recent.clear()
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
        if not pcm:
            return
        self._update_floor(main_chunk, result)
        floor = float(self.noise_floor if self.noise_floor is not None else result.rssi)
        snr = max(0.0, float(result.rssi) - floor)
        self.snr = snr
        self.peak = max(self.peak, float(result.rssi))
        kind = "voice"
        if config.NOISE_GATE:
            try:
                kind = analysis.classify(pcm)
            except Exception:  # noqa: BLE001
                kind = "noise"
        signal_kind = kind in ("voice", "tone")
        signal_ok = snr >= self.engine.profile.squelch_db and (
            not config.NOISE_GATE or signal_kind
        )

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
            wav.write(pcm)
            self.wav = wav
            self.path = path
            self.info = info
            self.rec_id = rec_id
            self.state = "candidate"
            self.started_candidate_at = now
            self.candidate_total = 1
            self.candidate_signal = 1 if signal_ok else 0
            self.candidate_noise = 1 if kind == "noise" else 0
            self.initial_tone = kind == "tone"
            self.last_signal_at = now if signal_ok else None
            self.recent = deque([signal_ok], maxlen=16)
            return

        if self.state == "candidate":
            if self.wav is None or self.info is None:
                self.state = "idle"
                return
            self.wav.write(pcm)
            self.candidate_total += 1
            if signal_ok:
                self.candidate_signal += 1
                self.last_signal_at = now
            if kind == "noise":
                self.candidate_noise += 1
            if now - self.started_candidate_at < 0.30:
                return
            accept = True
            if config.NOISE_GATE:
                accept = self.candidate_signal >= 1 or (
                    self.initial_tone and self.candidate_noise < self.candidate_total
                )
            if not accept:
                self._close_candidate(delete=True)
                self.state = "idle"
                log.debug(
                    "wideband %.4f MHz: rejected noise candidate (%d/%d signal)",
                    self.freq / 1e6, self.candidate_signal, self.candidate_total,
                )
                return
            info = self.info
            info.peak_snr = round(max(0.0, self.peak - floor), 1)
            info.rssi = round(self.peak, 1)
            self.state = "recording"
            self.last_active = now if signal_ok else self.started_candidate_at
            self.recent = deque([True if signal_ok else False], maxlen=16)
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
            self.recent.append(signal_ok)
            needed = max(1, len(self.recent) // 3)
            if signal_ok and sum(self.recent) >= needed:
                self.last_active = now
            profile = self.engine.profile
            max_bytes = (
                profile.max_record_seconds or config.MAX_RECORD_SECONDS
            ) * config.AUDIO_SR * 2
            if (now - self.last_active) * 1000.0 >= profile.hang_ms:
                await self._finish_recording()
            elif self.wav.data_bytes >= max_bytes:
                await self._finish_recording()


async def scan_group(
    engine,
    group: list[tuple[int, str, str | None]],
) -> None:
    """Scan one group of profile frequencies sharing the receiver span."""
    source = wideband_source(engine)
    if source is None or len(group) < 2:
        # Caller handles single entries via the sequential path.
        for item in group:
            await engine._channel(*item)
        return
    sample_rate = wideband_span_hz(source, engine)
    f_min = min(item[0] for item in group)
    f_max = max(item[0] for item in group)
    center = int(round((f_min + f_max) / 2.0))
    main_mode = str(group[0][1] or "nfm")

    engine.current_mode = main_mode
    engine.current_freq = center
    engine.lo_freq = center
    engine._offset_hz = 0
    engine._apply_mode_bandwidth(main_mode)
    await engine.device.tune(center, main_mode)
    settle = max(0, int(engine.profile.settle_ms)) / 1000.0
    if settle:
        await asyncio.sleep(settle)
    await engine._flush_stale_iq()

    channels = [
        WidebandChannel(engine, freq, mode, name, center, sample_rate)
        for freq, mode, name in group
    ]
    log.info(
        "wideband %.4f MHz center, span %.2f MHz: %s",
        center / 1e6, sample_rate / 1e6,
        ", ".join(f"{ch.freq / 1e6:.4f} {ch.mode}" for ch in channels),
    )
    set_spectrum_only(engine, True)
    idle_since = time.monotonic()
    last_state_emit = 0.0
    try:
        while (
            not engine._stop.is_set()
            and engine._manual is None
            and not engine._reload
        ):
            chunk = await engine._read()
            raw = chunk.iq_cu8
            if not raw:
                break
            iq = await run_dsp_thread(lambda payload=raw: parse_cu8_iq(payload))
            if not len(iq):
                continue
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
            await engine._emit_spectrum(chunk)
            now = time.monotonic()
            for channel, result in zip(channels, results):
                await channel.process(chunk, result, now)

            active_any = any(channel.state != "idle" for channel in channels)
            new_state = "recording" if active_any else "scanning"
            if new_state != engine.state:
                engine.state = new_state
                await engine._emit_state()
                last_state_emit = now
            elif now - last_state_emit >= 0.5:
                await engine._emit_state()
                last_state_emit = now
            if active_any:
                idle_since = now
            elif now - idle_since >= max(0.3, config.WIDEBAND_SCAN_DWELL_MS / 1000.0):
                break
    finally:
        for channel in channels:
            with contextlib.suppress(Exception):
                await channel.abort()
        set_spectrum_only(engine, False)
        if (
            not engine._stop.is_set()
            and engine._manual is None
            and not engine._reload
        ):
            engine.state = "scanning"
            with contextlib.suppress(Exception):
                await engine._emit_state()
