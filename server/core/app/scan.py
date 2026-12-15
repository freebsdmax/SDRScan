"""The scanning engine.

One engine owns one SDR.  It walks the frequency plan, measures the noise
level, and when a signal breaks the squelch it records audio to disk and
streams it to every connected client.  It runs even with zero clients
("shadow mode"), which is what lets the server fill the gaps when a client
disconnects.
"""
from __future__ import annotations

import asyncio
import contextlib
import logging
import re
import time
import uuid
from collections import deque
from datetime import datetime, timezone
from pathlib import Path
from typing import Awaitable, Callable

from . import analysis, config
from .models import RecordingInfo, ScanProfile, public_recording
from .recorder import WavWriter
from .storage import Storage
from .tuners.base import AudioChunk, SdrDevice

log = logging.getLogger(__name__)

PublishJson = Callable[[dict], Awaitable[None]]
PublishAudio = Callable[[dict, bytes], Awaitable[None]]


class ScanEngine:
    def __init__(
        self,
        device: SdrDevice,
        storage: Storage,
        publish_json: PublishJson,
        publish_audio: PublishAudio,
    ) -> None:
        self.device = device
        self.storage = storage
        self.publish_json = publish_json
        self.publish_audio = publish_audio

        self.profile = ScanProfile()
        self.state = "idle"
        self.current_freq = 0
        self.current_mode = "nfm"
        self.rssi = -100.0
        self.snr = 0.0
        self.noise_floor = -80.0

        self._task: asyncio.Task | None = None
        self._stop = asyncio.Event()
        self._manual: tuple[int, str] | None = None
        self._reload = False
        self._opened = False
        self._floor_init = False
        self._pre: deque[tuple[float, bytes, float]] = deque(maxlen=30)
        self._manual_record = False
        self._manual_wav: WavWriter | None = None
        self._manual_info: RecordingInfo | None = None
        self._manual_path: Path | None = None
        self._manual_bytes = 0

    # -- public control -------------------------------------------------
    def snapshot(self) -> dict:
        return {
            "sdr": self.device.info.id,
            "state": self.state,
            "freq": self.current_freq,
            "mode": self.current_mode,
            "rssi": round(self.rssi, 1),
            "snr": round(self.snr, 1),
            "noise_floor": round(self.noise_floor, 1),
            "profile": self.profile.name,
            "device": self.device.info.model_dump(),
            "manual_record": self._manual_record,
        }

    def set_profile(self, profile: ScanProfile) -> None:
        self.profile = profile
        self._reload = True

    async def start(self) -> None:
        if self._task is not None and not self._task.done():
            return
        self._manual = None
        self._stop = asyncio.Event()
        self._task = asyncio.create_task(self._run(), name=f"scan-{self.device.info.id}")

    async def stop(self) -> None:
        self._stop.set()
        self._manual = None
        task, self._task = self._task, None
        if task is not None:
            try:
                await asyncio.wait_for(task, timeout=5.0)
            except asyncio.TimeoutError:
                task.cancel()
                with contextlib.suppress(asyncio.CancelledError):
                    await task
        await self._safe_close()
        self.state = "idle"
        await self._emit_state()

    async def tune(self, freq: int, mode: str = "nfm") -> None:
        if self._task is None or self._task.done():
            await self.start()
        self._manual = (freq, mode)

    async def set_manual_record(self, on: bool) -> None:
        """Start/stop recording the manually tuned frequency."""
        if on:
            if self._manual is None:
                await self.publish_json(
                    {"type": "warn", "message": "manual record: tune a frequency first"}
                )
                return
            if self._manual_record:
                return
            self._manual_record = True
            await self._open_manual_record()
        else:
            if not self._manual_record:
                return
            self._manual_record = False
            await self._close_manual_record()
        await self._emit_state()

    async def _open_manual_record(self) -> None:
        freq, mode = self._manual or (self.current_freq, self.current_mode)
        rec_id = uuid.uuid4().hex[:16]
        started = datetime.now(timezone.utc)
        path = self._path_for(started, rec_id, freq, None)
        self._manual_wav = WavWriter(path, sample_rate=config.AUDIO_SR)
        self._manual_path = path
        self._manual_bytes = 0
        self._manual_info = RecordingInfo(
            id=rec_id,
            sdr=self.device.info.id,
            freq=freq,
            mode=mode,
            name=None,
            started_at=started,
            rssi=round(self.rssi, 1),
            peak_snr=round(self.snr, 1),
            sample_rate=config.AUDIO_SR,
            path=str(path),
        )
        await self.publish_json(
            {"type": "signal_start", "recording": public_recording(self._manual_info)}
        )

    async def _close_manual_record(self) -> None:
        wav, info, path = self._manual_wav, self._manual_info, self._manual_path
        self._manual_wav = None
        self._manual_info = None
        self._manual_path = None
        if wav is None or info is None:
            return

        size = wav.close()
        info.ended_at = datetime.now(timezone.utc)
        info.duration_ms = int(size / 2 / config.AUDIO_SR * 1000)
        info.size_bytes = size + 44
        if info.duration_ms < 200:
            if path is not None:
                path.unlink(missing_ok=True)
            await self.publish_json({"type": "signal_discard", "rec_id": info.id})
            return

        self.storage.add(info)
        await self.publish_json(
            {"type": "signal_end", "recording": public_recording(info)}
        )

    # -- lifecycle ------------------------------------------------------
    async def _ensure_open(self) -> None:
        if self._opened:
            return

        warned = False
        while not self._stop.is_set():
            try:
                await self.device.open()
                self._opened = True
                if warned:
                    log.info("SDR connection restored")
                return
            except asyncio.CancelledError:
                raise
            except Exception as exc:  # noqa: BLE001
                with contextlib.suppress(Exception):
                    await self.device.close()
                if not warned:
                    # rtl_tcp serves one client and needs a moment to return to
                    # accept() after the previous connection closes, so the first
                    # reconnect attempt can be refused.  Retry quietly.
                    log.warning("SDR connection failed (%s); retrying", exc)
                    self.state = "error"
                    await self._emit_state()
                    warned = True
                await asyncio.sleep(1.0)

        raise asyncio.CancelledError()

    async def _safe_close(self) -> None:
        self._opened = False
        with contextlib.suppress(Exception):
            await self.device.close()

    async def _run(self) -> None:
        try:
            while not self._stop.is_set():
                try:
                    await self._ensure_open()

                    if self._manual:
                        await self._listen(*self._manual)
                        continue

                    plan = self._build_plan()
                    if not plan:
                        self.state = "idle"
                        await self._emit_state()
                        await asyncio.sleep(0.5)
                        continue

                    self._reload = False
                    self.state = "scanning"
                    await self._emit_state()
                    for freq, mode, name in plan:
                        if self._stop.is_set() or self._reload:
                            break
                        await self._channel(freq, mode, name)
                except asyncio.CancelledError:
                    raise
                except Exception as exc:  # noqa: BLE001 - keep the engine alive
                    log.exception("scan loop error")
                    self.state = "error"
                    await self.publish_json({"type": "error", "message": str(exc)})
                    await self._safe_close()
                    await asyncio.sleep(3.0)
        except asyncio.CancelledError:
            pass
        finally:
            if self._manual_record:
                self._manual_record = False
                with contextlib.suppress(Exception):
                    await self._close_manual_record()
            await self._safe_close()
            self.state = "idle"

    # -- scan step ------------------------------------------------------
    def _build_plan(self) -> list[tuple[int, str, str | None]]:
        plan: list[tuple[int, str, str | None]] = []
        for entry in self.profile.entries:
            if not entry.enabled:
                continue
            if entry.kind == "freq" and entry.freq is not None:
                plan.append((entry.freq, entry.mode, entry.name))
            elif entry.kind == "range" and entry.start is not None and entry.end is not None:
                freq = entry.start
                while freq <= entry.end and len(plan) < 20_000:
                    plan.append((freq, entry.mode, entry.name))
                    freq += entry.step
        return plan

    async def _channel(self, freq: int, mode: str, name: str | None) -> None:
        self.current_freq = freq
        self.current_mode = mode
        self._pre.clear()

        await self.device.tune(freq, mode)
        await asyncio.sleep(self.profile.settle_ms / 1000.0)
        # throw away one block that may still belong to the previous frequency
        with contextlib.suppress(Exception):
            await self.device.read()

        deadline = time.time() + self.profile.measure_ms / 1000.0
        peak = -120.0
        chunks = 0
        signal_chunks = 0
        while time.time() < deadline and not self._stop.is_set():
            chunk = await self.device.read()
            if not chunk.pcm:
                continue
            self._pre.append((chunk.ts, chunk.pcm, chunk.rssi))
            self._update_floor(chunk.rssi)
            self.rssi = chunk.rssi
            peak = max(peak, chunk.rssi)

            chunks += 1
            if config.NOISE_GATE and chunk.rssi >= self.noise_floor:
                if analysis.is_signal(analysis.classify(chunk.pcm)):
                    signal_chunks += 1

        self.snr = peak - self.noise_floor
        await self._emit_state()

        wanted = self.snr >= self.profile.squelch_db
        if wanted and config.NOISE_GATE:
            # At least a third of the measured blocks must look like a real
            # signal; a single noise burst is not enough to start a recording.
            if signal_chunks * 3 < max(1, chunks):
                wanted = False

        if wanted:
            await self._record(freq, mode, name, peak)

    # -- recording ------------------------------------------------------
    async def _record(self, freq: int, mode: str, name: str | None, peak: float) -> None:
        rec_id = uuid.uuid4().hex[:16]
        started = datetime.now(timezone.utc)
        path = self._path_for(started, rec_id, freq, name)
        wav = WavWriter(path, sample_rate=config.AUDIO_SR)

        info = RecordingInfo(
            id=rec_id,
            sdr=self.device.info.id,
            freq=freq,
            mode=mode,
            name=name,
            started_at=started,
            peak_snr=round(peak - self.noise_floor, 1),
            rssi=round(peak, 1),
            sample_rate=config.AUDIO_SR,
            path=str(path),
        )

        # include the pre-roll from the moment the signal actually appeared
        pre = list(self._pre)
        threshold = self.noise_floor + self.profile.squelch_db
        start_idx = 0
        for i, (_, _, rssi) in enumerate(pre):
            if rssi >= threshold:
                start_idx = i
                break
        for _, pcm, _ in pre[start_idx:]:
            wav.write(pcm)

        self.state = "recording"
        await self._emit_state()
        await self.publish_json({"type": "signal_start", "recording": public_recording(info)})

        last_active = time.time()
        seq = 0
        recent: deque[bool] = deque(maxlen=16)
        while not self._stop.is_set() and self._manual is None:
            chunk = await self.device.read()
            if not chunk.pcm:
                continue

            self.rssi = chunk.rssi
            self.snr = chunk.rssi - self.noise_floor
            is_signal = self.snr >= self.profile.squelch_db
            if is_signal and config.NOISE_GATE:
                is_signal = analysis.is_signal(analysis.classify(chunk.pcm))
            recent.append(is_signal)
            # Keep the recording alive only while the signal is reasonably
            # continuous; isolated noise spikes should not extend it.
            needed = max(1, len(recent) // 3)
            if is_signal and sum(recent) >= needed:
                last_active = time.time()

            wav.write(chunk.pcm)
            await self.publish_audio(
                {
                    "type": "audio",
                    "rec_id": rec_id,
                    "seq": seq,
                    "sr": config.AUDIO_SR,
                    "rssi": round(chunk.rssi, 1),
                },
                chunk.pcm,
            )
            seq += 1

            if seq % 5 == 0:
                await self._emit_state()
            if (time.time() - last_active) * 1000.0 > self.profile.hang_ms:
                break
            if wav.data_bytes >= (self.profile.max_record_seconds or config.MAX_RECORD_SECONDS) * config.AUDIO_SR * 2:
                break

        size = wav.close()
        info.ended_at = datetime.now(timezone.utc)
        info.duration_ms = int(size / 2 / config.AUDIO_SR * 1000)
        info.size_bytes = size + 44

        if info.duration_ms < self.profile.min_signal_ms:
            path.unlink(missing_ok=True)
            await self.publish_json({"type": "signal_discard", "rec_id": rec_id})
        else:
            self.storage.add(info)
            await self.publish_json({"type": "signal_end", "recording": public_recording(info)})

        self.state = "scanning"
        await self._emit_state()

    # -- manual listening ----------------------------------------------
    async def _listen(self, freq: int, mode: str) -> None:
        await self._ensure_open()
        self.current_freq = freq
        self.current_mode = mode
        self._pre.clear()
        await self.device.tune(freq, mode)
        self.state = "listening"
        await self._emit_state()

        errors = 0
        seq = 0
        last_emit = 0.0
        while self._manual == (freq, mode) and not self._stop.is_set():
            try:
                chunk: AudioChunk = await self.device.read()
                errors = 0
            except Exception as exc:  # noqa: BLE001
                errors += 1
                if errors > 5:
                    raise
                await self.publish_json({"type": "warn", "message": f"read failed: {exc}"})
                await asyncio.sleep(0.5)
                continue

            if not chunk.pcm:
                continue
            self.rssi = chunk.rssi
            self._update_floor(chunk.rssi)
            self.snr = chunk.rssi - self.noise_floor
            audio_id = (
                self._manual_info.id
                if self._manual_record and self._manual_info is not None
                else "live"
            )
            await self.publish_audio(
                {
                    "type": "audio",
                    "rec_id": audio_id,
                    "seq": seq,
                    "sr": config.AUDIO_SR,
                    "rssi": round(chunk.rssi, 1),
                },
                chunk.pcm,
            )
            seq += 1

            if self._manual_record and self._manual_wav is not None:
                self._manual_wav.write(chunk.pcm)
                self._manual_bytes += len(chunk.pcm)
                limit = (
                    self.profile.max_record_seconds or config.MAX_RECORD_SECONDS
                ) * config.AUDIO_SR * 2
                if self._manual_bytes >= limit:
                    await self.set_manual_record(False)

            now = time.time()
            if now - last_emit > 0.5:
                last_emit = now
                await self._emit_state()

        if self._manual_record:
            self._manual_record = False
            await self._close_manual_record()

    # -- helpers --------------------------------------------------------
    def _update_floor(self, rssi: float) -> None:
        if not self._floor_init:
            self.noise_floor = rssi
            self._floor_init = True
            return
        if rssi < self.noise_floor:
            self.noise_floor = self.noise_floor * 0.5 + rssi * 0.5
        else:
            self.noise_floor += 0.02
        self.noise_floor = max(-130.0, min(-20.0, self.noise_floor))

    async def _emit_state(self) -> None:
        await self.publish_json({"type": "state", **self.snapshot()})

    @staticmethod
    def _path_for(started: datetime, rec_id: str, freq: int, name: str | None) -> Path:
        """Human readable file name: 2026-12-13_14-35-22_VHF-call.wav."""
        local = started.astimezone()
        stamp = local.strftime("%Y-%m-%d_%H-%M-%S")

        label = (name or "").strip()
        if label:
            label = re.sub(r"[^\w\-]+", "_", label, flags=re.UNICODE).strip("_")[:40]
        if not label:
            label = f"{freq / 1e6:.4f}MHz"

        folder = config.AUDIO_DIR / f"{local:%Y}" / f"{local:%m}" / f"{local:%d}"
        path = folder / f"{stamp}_{label}.wav"
        if path.exists():
            path = folder / f"{stamp}_{label}_{rec_id[:6]}.wav"
        return path
