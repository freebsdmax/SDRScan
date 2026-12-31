# SPDX-License-Identifier: GPL-3.0-or-later
"""Digital voice decoder child process (DSD-FME) and its RIGCTL bridge.

The tuner demodulates IQ into 48 kHz discriminator PCM (``AudioChunk.digital_pcm``);
this module pipes that into DSD-FME stdin and turns its 8 kHz decoded voice
output into the 16 kHz mono PCM the rest of the server already speaks.

DSD-FME's trunking support asks a RIGCTL server to move the VFO to a granted
voice channel.  A tiny RIGCTL server lives here and forwards those requests to
the scan engine, which shifts the software VFO (or retunes the dongle) while
the same decoder keeps running.
"""
from __future__ import annotations

import asyncio
import contextlib
import logging
import os
import queue
import re
import shutil
import subprocess
import sys
import threading
import time
from pathlib import Path
from typing import Awaitable, Callable

import numpy as np

from . import config
from .tuners.base import DIGITAL_MODES

log = logging.getLogger(__name__)

INPUT_SR = 48000
OUTPUT_SR = 8000

# CLI mode flag; DSD-FME stdout format at pulse_digi_rate_out = 8000.
MODE_ARGS: dict[str, tuple[str, ...]] = {
    "p25": ("-ft",),       # P25 Phase 1 + Phase 2 (+ generic DMR trunking)
    "dmr": ("-fs",),       # DMR BS / MS simplex and trunked systems
    "nxdn": ("-fi",),      # NXDN48 (4800 baud)
    "nxdn96": ("-fn",),    # NXDN96 (9600 baud)
}
# Output channels: p25/dmr carry slot 1 on the left and slot 2 on the right.
MODE_CHANNELS: dict[str, int] = {"p25": 2, "dmr": 2, "nxdn": 1, "nxdn96": 1}

_ANSI_RE = re.compile(r"\x1b\[[0-9;]*[A-Za-z]")
_TG_RE = re.compile(r"\b(?:TG|TGT|Target)\s*[:=]?\s*(\d{1,8})\b", re.IGNORECASE)
_SRC_RE = re.compile(r"\b(?:Source|SRC)\s*[:=]?\s*(\d{1,8})\b", re.IGNORECASE)
_NAC_RE = re.compile(r"\bNAC(?:\s*/\s*CC)?\s*[:=]?\s*([0-9A-Fa-f]{2,3})\b")
_RAN_RE = re.compile(r"\bRAN\s*[:=]?\s*(\d{1,2})\b")
_CC_RE = re.compile(r"\bColor Code\s*[:=]?\s*(\d{1,2})\b", re.IGNORECASE)
_SLOT_RE = re.compile(r"\bSlot\s+(\d)\b", re.IGNORECASE)
_SYNC_RE = re.compile(r"\bSync:\s*([+-])\s*([A-Za-z0-9/]+)")


def _exe_name() -> str:
    return "dsd-fme.exe" if os.name == "nt" else "dsd-fme"


def _candidate_dirs() -> list[Path]:
    dirs: list[Path] = []
    env = os.environ.get("SDRSCAN_DSD_FME", "").strip()
    if env:
        path = Path(env).expanduser()
        dirs.append(path.parent if path.is_file() else path)
    if getattr(sys, "frozen", False):
        base = Path(sys.executable).resolve().parent
        dirs.extend([base / "dsd-fme", base / "vendor" / "windows-dsd-fme", base])
    dirs.extend([
        config.PROJECT_DIR / "vendor" / "windows-dsd-fme",
        config.PROJECT_DIR / "vendor" / "linux-dsd-fme",
        config.PROJECT_DIR / "vendor" / "dsd-fme",
        config.PROJECT_DIR / "dsd-fme",
    ])
    return dirs


def find_dsd_fme() -> str | None:
    """Locate the DSD-FME executable (bundled, env override or PATH)."""
    env = os.environ.get("SDRSCAN_DSD_FME", "").strip()
    names = [_exe_name()]
    if os.name != "nt":
        names.append("dsd-fme")
        # Android packages the native executable as a jniLib so it is
        # extracted into the read-only, executable nativeLibraryDir.
        names.append("libsdr_dsd_fme.so")
    if env:
        path = Path(env).expanduser()
        if path.is_file():
            return str(path)
        for name in names:
            candidate = path / name
            if candidate.is_file():
                return str(candidate)
    for directory in _candidate_dirs():
        for name in names:
            candidate = directory / name
            if candidate.is_file():
                return str(candidate)
    return shutil.which("dsd-fme")


def _resolve_config_path(value: str) -> Path | None:
    text = (value or "").strip()
    if not text:
        return None
    path = Path(text).expanduser()
    if not path.is_absolute():
        path = config.BASE_DIR / path
    return path if path.is_file() else None


class _RigctlServer:
    """Minimal RIGCTL server that DSD-FME talks to when trunking."""

    def __init__(self, decoder: "DsdFmeDecoder") -> None:
        self.decoder = decoder
        self.server: asyncio.AbstractServer | None = None
        self.port = 0

    async def start(self) -> int:
        self.server = await asyncio.start_server(self._handle, "127.0.0.1", 0)
        self.port = self.server.sockets[0].getsockname()[1]
        return self.port

    async def stop(self) -> None:
        server, self.server = self.server, None
        if server is None:
            return
        server.close()
        with contextlib.suppress(Exception):
            await asyncio.wait_for(server.wait_closed(), timeout=1.0)

    async def _handle(self, reader: asyncio.StreamReader, writer: asyncio.StreamWriter) -> None:
        try:
            while True:
                line = await reader.readline()
                if not line:
                    break
                cmd = line.decode("ascii", "replace").strip()
                reply = await self.decoder.handle_rigctl(cmd)
                writer.write(reply.encode("ascii", "replace"))
                await asyncio.wait_for(writer.drain(), timeout=1.0)
        except (asyncio.CancelledError, GeneratorExit):
            pass
        except Exception:  # noqa: BLE001
            pass
        finally:
            with contextlib.suppress(Exception):
                writer.close()


class DsdFmeDecoder:
    """One running DSD-FME process for one digital mode."""

    def __init__(
        self,
        mode: str,
        *,
        trunking: bool,
        on_tune: Callable[[int], Awaitable[bool]],
        get_freq: Callable[[], int],
    ) -> None:
        if mode not in MODE_ARGS:
            raise ValueError(f"unsupported digital mode: {mode}")
        self.mode = mode
        self.channels = MODE_CHANNELS[mode]
        self.trunking = bool(trunking and config.DSD_TRUNKING)
        self._on_tune = on_tune
        self._get_freq = get_freq
        self.exe: str | None = None
        self._rigctl = _RigctlServer(self)
        self._proc: subprocess.Popen | None = None
        self._threads: list[threading.Thread] = []
        self._input: queue.Queue[bytes | None] = queue.Queue(maxsize=64)
        self._output = bytearray()
        self._output_lock = threading.Lock()
        self._last_output = 0.0
        self._closing = False
        self._last_lines: list[str] = []
        self._meta_lock = threading.Lock()
        self._meta: dict = {
            "sync": False, "tg": None, "src": None, "nac": None,
            "ran": None, "cc": None, "slot": None,
        }

    # -- lifecycle ------------------------------------------------------
    async def start(self) -> None:
        exe = find_dsd_fme()
        if not exe:
            raise FileNotFoundError("DSD-FME executable not found")
        self.exe = exe
        args = [exe, *MODE_ARGS[self.mode], "-i", "-", "-o", "-", "-s", "48000"]
        if self.trunking:
            port = await self._rigctl.start()
            args += ["-T", "-U", str(port)]
            channel_map = _resolve_config_path(config.DSD_CHANNEL_MAP)
            if channel_map is not None:
                args += ["-C", str(channel_map)]
            group_list = _resolve_config_path(config.DSD_GROUP_LIST)
            if group_list is not None:
                args += ["-G", str(group_list)]

        creationflags = 0
        if os.name == "nt":
            creationflags = getattr(subprocess, "CREATE_NO_WINDOW", 0)
        env = dict(os.environ)
        # Cygwin prints a bash warning otherwise when starting without a tty.
        env.setdefault("CYGWIN", "nodosfilewarning")
        try:
            self._proc = subprocess.Popen(
                args,
                stdin=subprocess.PIPE,
                stdout=subprocess.PIPE,
                stderr=subprocess.PIPE,
                cwd=str(Path(exe).resolve().parent),
                env=env,
                bufsize=0,
                creationflags=creationflags,
            )
        except Exception:
            await self._rigctl.stop()
            raise
        self._closing = False
        for target, name in (
            (self._writer_loop, "dsd-stdin"),
            (self._stdout_loop, "dsd-stdout"),
            (self._stderr_loop, "dsd-stderr"),
        ):
            thread = threading.Thread(target=target, name=f"{name}-{self.mode}", daemon=True)
            thread.start()
            self._threads.append(thread)
        await asyncio.sleep(0.03)
        if self._proc.poll() is not None:
            tail = " | ".join(self._last_lines[-3:])
            raise RuntimeError(f"DSD-FME exited immediately ({self._proc.returncode}): {tail}")
        log.info("DSD-FME started: mode=%s trunking=%s exe=%s", self.mode, self.trunking, exe)

    @property
    def alive(self) -> bool:
        proc = self._proc
        return proc is not None and proc.poll() is None and not self._closing

    async def stop(self) -> None:
        self._closing = True
        with contextlib.suppress(Exception):
            self._input.put_nowait(None)
        proc, self._proc = self._proc, None
        if proc is not None:
            with contextlib.suppress(Exception):
                if proc.stdin is not None:
                    proc.stdin.close()
            with contextlib.suppress(Exception):
                if proc.poll() is None:
                    proc.terminate()
            try:
                await asyncio.wait_for(asyncio.to_thread(proc.wait), timeout=1.5)
            except Exception:  # noqa: BLE001
                with contextlib.suppress(Exception):
                    proc.kill()
                with contextlib.suppress(Exception):
                    await asyncio.wait_for(asyncio.to_thread(proc.wait), timeout=1.0)
            for pipe in (proc.stdout, proc.stderr):
                with contextlib.suppress(Exception):
                    if pipe is not None:
                        pipe.close()
        for thread in self._threads:
            with contextlib.suppress(Exception):
                thread.join(timeout=0.5)
        self._threads.clear()
        await self._rigctl.stop()
        with self._output_lock:
            self._output.clear()

    # -- audio in/out ---------------------------------------------------
    def feed(self, pcm48: bytes) -> None:
        if not pcm48 or not self.alive:
            return
        try:
            self._input.put_nowait(pcm48)
        except queue.Full:
            # Never stall the scan loop: drop the oldest discriminator block.
            with contextlib.suppress(queue.Empty):
                self._input.get_nowait()
            with contextlib.suppress(queue.Full):
                self._input.put_nowait(pcm48)

    async def read_pcm16(self, target_bytes: int) -> bytes:
        """Return ``target_bytes`` of 16 kHz mono PCM (zeros when silent)."""
        if target_bytes <= 0:
            return b""
        channels = self.channels
        frame_bytes = channels * 2
        raw_target = target_bytes if channels == 2 else target_bytes // 2
        if not self.alive and not self._peek_output():
            return bytes(target_bytes)

        # If voice is actively flowing, give the child a couple of ms to fill
        # the current block; never wait while it is silent.
        if not self._has_output(raw_target):
            with self._output_lock:
                buffered = len(self._output)
                recent = (time.monotonic() - self._last_output) < 0.3
            if buffered > 0 and recent:
                await asyncio.sleep(0.004)

        with self._output_lock:
            available = len(self._output) - (len(self._output) % frame_bytes)
            take = min(available, raw_target)
            take -= take % frame_bytes
            raw = bytes(self._output[:take]) if take > 0 else b""
            if take > 0:
                del self._output[:take]

        out16 = self._raw_to_pcm16(raw)
        if len(out16) < target_bytes:
            out16 += bytes(target_bytes - len(out16))
        elif len(out16) > target_bytes:
            out16 = out16[:target_bytes]
        return out16

    async def read_pcm16_wait(self, target_bytes: int, timeout: float = 0.15) -> bytes:
        """Offline playback: wait up to ``timeout`` for enough decoded output
        (zero-padded when the channel is silent / has no sync)."""
        if target_bytes <= 0:
            return b""
        raw_target = target_bytes if self.channels == 2 else target_bytes // 2
        deadline = time.monotonic() + max(0.0, timeout)
        while self.alive and not self._has_output(raw_target):
            if time.monotonic() >= deadline:
                break
            await asyncio.sleep(0.003)
        return await self.read_pcm16(target_bytes)

    def clear_output(self) -> None:
        with self._output_lock:
            self._output.clear()

    def _has_output(self, needed: int) -> bool:
        with self._output_lock:
            return len(self._output) >= needed

    def _peek_output(self) -> bool:
        with self._output_lock:
            return bool(self._output)

    def _raw_to_pcm16(self, raw: bytes) -> bytes:
        if not raw:
            return b""
        arr = np.frombuffer(raw, dtype="<i2")
        if len(arr) == 0:
            return b""
        if self.channels == 2:
            # P25 duplicates mono voice on both channels; DMR puts slot 1 on
            # the left and slot 2 on the right.  Averaging is safe in both
            # cases (summing duplicated P25 voice would clip at full scale).
            frames = arr.reshape(-1, 2).astype(np.int32)
            mono = ((frames[:, 0] + frames[:, 1]) // 2).astype(np.int16)
        else:
            mono = arr.astype(np.int16, copy=False)
        n = len(mono)
        if n == 0:
            return b""
        # 8 kHz -> 16 kHz: interleave the sample and the midpoint to the next one.
        up = np.empty(n * 2, dtype=np.int16)
        up[0::2] = mono
        if n > 1:
            up[1:-1:2] = ((mono[:-1].astype(np.int32) + mono[1:]) // 2).astype(np.int16)
        up[-1] = mono[-1]
        return up.tobytes()

    # -- worker threads -------------------------------------------------
    def _writer_loop(self) -> None:
        proc = self._proc
        assert proc is not None
        try:
            while True:
                item = self._input.get()
                if item is None:
                    break
                if proc.stdin is None:
                    break
                proc.stdin.write(item)
                proc.stdin.flush()
        except Exception:  # noqa: BLE001 - child closed its stdin
            pass

    def _stdout_loop(self) -> None:
        proc = self._proc
        assert proc is not None
        try:
            while True:
                if proc.stdout is None:
                    break
                data = proc.stdout.read(4096)
                if not data:
                    break
                with self._output_lock:
                    self._output.extend(data)
                    self._last_output = time.monotonic()
                    # Guard against unbounded growth if the child runs ahead.
                    if len(self._output) > (INPUT_SR * 4):
                        del self._output[: len(self._output) - INPUT_SR * 2]
        except Exception:  # noqa: BLE001
            pass

    def _stderr_loop(self) -> None:
        proc = self._proc
        assert proc is not None
        try:
            while True:
                if proc.stderr is None:
                    break
                raw = proc.stderr.readline()
                if not raw:
                    break
                line = _ANSI_RE.sub("", raw.decode("utf-8", "replace")).strip()
                if not line:
                    continue
                self._last_lines.append(line)
                if len(self._last_lines) > 40:
                    del self._last_lines[:10]
                self._parse_line(line)
                low = line.lower()
                if any(word in low for word in ("error", "failure", "couldn't", "not found", "exiting")):
                    log.warning("dsd-fme[%s]: %s", self.mode, line[:200])
                else:
                    log.debug("dsd-fme[%s]: %s", self.mode, line[:200])
        except Exception:  # noqa: BLE001
            pass
        finally:
            with self._meta_lock:
                self._meta["sync"] = False

    def _parse_line(self, line: str) -> None:
        updates: dict = {}
        match = _SYNC_RE.search(line)
        if match:
            updates["sync"] = match.group(1) == "+"
        if "Lost Sync" in line or "Signal Lost" in line:
            updates["sync"] = False
        m = _TG_RE.search(line)
        if m:
            updates["tg"] = int(m.group(1))
        m = _SRC_RE.search(line)
        if m:
            updates["src"] = int(m.group(1))
        m = _NAC_RE.search(line)
        if m:
            updates["nac"] = m.group(1).upper()
        m = _RAN_RE.search(line)
        if m:
            updates["ran"] = int(m.group(1))
        m = _CC_RE.search(line)
        if m:
            updates["cc"] = int(m.group(1))
        m = _SLOT_RE.search(line)
        if m:
            updates["slot"] = int(m.group(1))
        if updates:
            with self._meta_lock:
                self._meta.update(updates)

    # -- RIGCTL commands ------------------------------------------------
    async def handle_rigctl(self, cmd: str) -> str:
        if not cmd:
            return "RPRT 0\n"
        head = cmd[0]
        if head == "f" and cmd.strip() == "f":
            try:
                freq = int(self._get_freq())
            except Exception:  # noqa: BLE001
                freq = 0
            return f"{freq}\n"
        if head in ("F", "f"):
            parts = cmd.split()
            if len(parts) >= 2:
                try:
                    freq = int(round(float(parts[1])))
                except ValueError:
                    return "RPRT 1\n"
                try:
                    ok = await self._on_tune(freq)
                except Exception:  # noqa: BLE001
                    log.exception("RIGCTL tune failed")
                    ok = False
                return "RPRT 0\n" if ok else "RPRT 1\n"
            return "RPRT 1\n"
        if head == "l":
            if "SQL" in cmd.upper():
                return "-70.0\n"
            return "-70.0\n"
        # "M NFM <bw>" and other RIGCTL setters are accepted as no-ops.
        return "RPRT 0\n"

    def info(self) -> dict:
        with self._meta_lock:
            meta = dict(self._meta)
        return {
            "available": True,
            "running": self.alive,
            "mode": self.mode,
            "trunking": self.trunking,
            **meta,
        }

    def status_line(self) -> str:
        """Last decoder message, for diagnostics/tests."""
        return self._last_lines[-1] if self._last_lines else ""
