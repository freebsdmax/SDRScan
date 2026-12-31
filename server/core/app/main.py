# SPDX-License-Identifier: GPL-3.0-or-later
"""FastAPI application: REST API and the WebSocket stream."""
from __future__ import annotations

import asyncio
import inspect
import contextlib
import json
import logging
import os
import sys
import time
from contextlib import asynccontextmanager
from datetime import datetime, timezone
from pathlib import Path

# Single-threaded BLAS avoids worker-thread spinning competing with the USB
# reader and real-time DSP; must be set before numpy is imported.
os.environ.setdefault("OPENBLAS_NUM_THREADS", "1")
os.environ.setdefault("OMP_NUM_THREADS", "1")
os.environ.setdefault("MKL_NUM_THREADS", "1")

from fastapi import FastAPI, HTTPException, Request, WebSocket, WebSocketDisconnect
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import FileResponse, Response

# Starlette >= 0.33 (desktop); the Android APK bundles FastAPI 0.99 / Starlette 0.27.
try:
    from starlette.websockets import WebSocketDisconnected
    _WS_CLOSED_ERRORS = (WebSocketDisconnect, WebSocketDisconnected)
except ImportError:
    _WS_CLOSED_ERRORS = (WebSocketDisconnect,)

from . import __version__, config, sysmon, updater
from . import iq as iq_engine
from .hub import Client, Hub
from .models import ScanProfile, default_profile, public_recording
from .scan import ScanEngine
from .storage import Storage
from .tuners import RtlProcessManager, create_devices

log = logging.getLogger("sdrscan")


# --------------------------------------------------------------------------
# application state
# --------------------------------------------------------------------------
class AppState:
    def __init__(self) -> None:
        self.storage: Storage | None = None
        self.engine: ScanEngine | None = None
        self.hub = Hub()
        self.device = None
        self.process_manager: RtlProcessManager | None = None
        self.started_at = time.time()
        self.purge_task: asyncio.Task | None = None
        self.state_task: asyncio.Task | None = None


state = AppState()


def load_profile() -> ScanProfile:
    try:
        if config.PROFILE_PATH.exists():
            return ScanProfile.model_validate_json(config.PROFILE_PATH.read_text("utf-8"))
    except Exception:  # noqa: BLE001
        log.exception("cannot read %s, using the default profile", config.PROFILE_PATH)
    profile = default_profile()
    save_profile(profile)
    return profile


def save_profile(profile: ScanProfile) -> None:
    try:
        config.DATA_DIR.mkdir(parents=True, exist_ok=True)
        config.PROFILE_PATH.write_text(
            profile.model_dump_json(indent=2), encoding="utf-8"
        )
    except Exception:  # noqa: BLE001
        log.exception("cannot save profile")


async def _purge_loop() -> None:
    while True:
        try:
            removed = await asyncio.to_thread(
                state.storage.purge, config.RETENTION_HOURS
            )
            if removed:
                log.info("purged %s old recordings", removed)
        except Exception:  # noqa: BLE001
            log.exception("purge failed")
        await asyncio.sleep(config.PURGE_INTERVAL_SECONDS)


async def _state_writer() -> None:
    """Write the live state to a local file so the server window needs no HTTP."""
    while True:
        try:
            if state.engine is not None:
                payload = dict(state.engine.snapshot())
                payload["profile_data"] = state.engine.profile.model_dump(mode="json")
                payload["clients"] = [
                    {"address": client.address, "connected_at": client.connected_at.isoformat()}
                    for client in sorted(state.hub.clients, key=lambda item: item.connected_at)
                ]
                payload["updated_at"] = datetime.now(timezone.utc).isoformat()

                config.STATE_PATH.parent.mkdir(parents=True, exist_ok=True)
                tmp = config.STATE_PATH.with_suffix(".tmp")
                tmp.write_text(json.dumps(payload, ensure_ascii=False), "utf-8")
                for attempt in range(5):
                    try:
                        os.replace(tmp, config.STATE_PATH)
                        break
                    except PermissionError:
                        if attempt == 4:
                            # The server window or an antivirus had the file open;
                            # the next tick will refresh it anyway.
                            log.warning("state file is busy; skipping this update")
                        else:
                            await asyncio.sleep(0.05)
        except Exception:  # noqa: BLE001
            log.exception("state writer failed")
        await asyncio.sleep(1.0)


@asynccontextmanager
async def lifespan(_: FastAPI):
    logging.basicConfig(
        level=logging.INFO,
        stream=sys.stdout,
        format="%(asctime)s %(levelname)-7s %(name)s: %(message)s",
    )
    config.DATA_DIR.mkdir(parents=True, exist_ok=True)
    config.AUDIO_DIR.mkdir(parents=True, exist_ok=True)
    # Silent self-update context: in the frozen Windows build the installer
    # target is the folder containing sdrscan-server.exe; in source/Linux
    # checkouts it is the server/install root (next to config.json).
    install_root = (
        Path(sys.executable).resolve().parent if config.FROZEN else config.SERVER_DIR
    )
    updater.init(
        install_root=install_root,
        core_dir=config.CORE_DIR,
        state_dir=config.STATE_PATH.parent,
        current_version=__version__,
        frozen=config.FROZEN,
    )

    state.storage = Storage(config.DB_PATH, config.AUDIO_DIR)
    state.device, state.process_manager = await create_devices(config.BACKEND)
    state.engine = ScanEngine(
        state.device,
        state.storage,
        state.hub.publish_json,
        state.hub.publish_audio,
    )
    state.engine.set_profile(load_profile())
    state.engine.restore_last_tune()
    await state.engine.start(clear_manual=False)
    state.purge_task = asyncio.create_task(_purge_loop(), name="purge")
    state.state_task = asyncio.create_task(_state_writer(), name="state-writer")

    log.info(
        "SDR Scan %s | backend=%s | device=%s | config=%s",
        __version__, state.device.info.driver, state.device.info.name, config.CONFIG_PATH,
    )
    if state.engine is not None:
        log.info("devices: %s", ", ".join(
            f"{item.get('name')} [{item.get('driver')}]"
            for item in state.engine.devices_snapshot().get("devices", [state.device.info.model_dump()])
        ))
    log.info("server on %s:%s", config.HOST, config.PORT)
    lan = config.lan_address()
    if lan:
        log.info("LAN address: %s:%s", lan, config.PORT)
    try:
        yield
    finally:
        if state.purge_task:
            state.purge_task.cancel()
            with contextlib.suppress(asyncio.CancelledError):
                await state.purge_task
        if state.state_task:
            state.state_task.cancel()
            with contextlib.suppress(asyncio.CancelledError):
                await state.state_task
        if state.engine:
            await state.engine.stop()
        if state.device:
            with contextlib.suppress(Exception):
                await state.device.close()
        if state.process_manager is not None:
            with contextlib.suppress(Exception):
                await state.process_manager.close()
            state.process_manager = None


class TrafficCounterMiddleware:
    """Count HTTP body and WebSocket frame bytes for the server's own pid.

    Pure ASGI (no BaseHTTPMiddleware) so it works both on desktop Starlette
    and on the older Starlette bundled with the Android/Chaquopy build.
    """

    def __init__(self, app):
        self.app = app

    async def __call__(self, scope, receive, send):
        if scope.get("type") not in ("http", "websocket"):
            await self.app(scope, receive, send)
            return

        async def counted_receive():
            message = await receive()
            kind = message.get("type")
            if kind == "http.request":
                body = message.get("body")
                if body:
                    sysmon.add_rx(len(body))
            elif kind == "websocket.receive":
                text = message.get("text")
                if text is not None:
                    sysmon.add_rx(len(text.encode("utf-8")))
                data = message.get("bytes")
                if data is not None:
                    sysmon.add_rx(len(data))
            return message

        async def counted_send(message):
            kind = message.get("type")
            if kind == "http.response.body":
                body = message.get("body")
                if body:
                    sysmon.add_tx(len(body))
            elif kind == "websocket.send":
                text = message.get("text")
                if text is not None:
                    sysmon.add_tx(len(text.encode("utf-8")))
                data = message.get("bytes")
                if data is not None:
                    sysmon.add_tx(len(data))
            await send(message)

        await self.app(scope, counted_receive, counted_send)


app = FastAPI(
    title="SDR Scan",
    version=__version__,
    lifespan=lifespan,
    docs_url=None,
    redoc_url=None,
    openapi_url=None,
)
app.add_middleware(
    CORSMiddleware,
    allow_origins=["*"],
    allow_methods=["*"],
    allow_headers=["*"],
)
app.add_middleware(TrafficCounterMiddleware)


# --------------------------------------------------------------------------
# REST API
# --------------------------------------------------------------------------
@app.get("/api/health")
async def health() -> dict:
    assert state.storage is not None
    assert state.engine is not None
    devices = state.engine.devices_snapshot().get("devices") or [state.device.info.model_dump()]
    return {
        "ok": True,
        "version": __version__,
        "uptime_s": int(time.time() - state.started_at),
        "backend": state.device.info.driver,
        "device": state.device.info.model_dump(),
        "devices": devices,
        "clients": state.hub.online,
        "recordings": state.storage.count(),
        "engine": state.engine.state,
    }


@app.get("/api/system")
async def system_stats() -> dict:
    """Host and per-process resource usage (unauthenticated, like /api/health)."""
    return await asyncio.to_thread(sysmon.snapshot)


@app.get("/api/update/check")
async def update_check() -> dict:
    """Latest stable and beta server releases from GitHub Releases."""
    try:
        return await asyncio.to_thread(updater.check_releases, __version__)
    except updater.UpdateError as exc:
        raise HTTPException(status_code=502, detail=str(exc)) from exc


@app.get("/api/update/status")
async def update_status() -> dict:
    """Progress of the current/last silent server self-update."""
    return updater.get_status()


@app.post("/api/update/start")
async def update_start(request: Request) -> dict:
    """Start a silent background update ("stable" or "beta" channel)."""
    try:
        payload = await request.json()
    except Exception as exc:  # noqa: BLE001
        raise HTTPException(status_code=400, detail="invalid JSON body") from exc
    if not isinstance(payload, dict):
        raise HTTPException(status_code=400, detail="JSON object expected")
    channel = str(payload.get("channel") or "stable").strip().lower()
    if channel not in updater.CHANNELS:
        raise HTTPException(status_code=400, detail="channel must be 'stable' or 'beta'")
    raw_version = payload.get("version")
    version = str(raw_version).strip() if raw_version not in (None, "") else None
    try:
        return await asyncio.to_thread(updater.start_update, channel, version)
    except updater.UpdateError as exc:
        raise HTTPException(status_code=409, detail=str(exc)) from exc


@app.get("/api/status")
async def status() -> dict:
    assert state.engine is not None
    return state.engine.snapshot()


@app.get("/api/uvd")
async def uvd_status() -> dict:
    assert state.engine is not None
    return state.engine.uvd_snapshot()


@app.get("/api/sdrs")
async def sdrs() -> list[dict]:
    assert state.engine is not None
    return state.engine.devices_snapshot().get("devices") or [state.device.info.model_dump()]


@app.get("/api/mock/config")
async def mock_config_get() -> dict:
    settings = config.mock_settings()
    status_fn = getattr(state.device, "mock_status", None)
    status = status_fn() if callable(status_fn) else {"active": False}
    return {"ok": True, "settings": settings, "status": status}


@app.post("/api/mock/config")
async def mock_config_post(request: Request) -> dict:
    try:
        payload = await request.json()
    except Exception as exc:  # noqa: BLE001
        raise HTTPException(status_code=400, detail="invalid JSON body") from exc
    if not isinstance(payload, dict):
        raise HTTPException(status_code=400, detail="JSON object expected")
    try:
        saved = await asyncio.to_thread(config.save_mock_settings, payload)
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    apply_fn = getattr(state.device, "apply_mock_settings", None)
    status = {"active": False}
    if callable(apply_fn):
        status = await asyncio.to_thread(apply_fn, saved)
    if state.engine is not None:
        with contextlib.suppress(Exception):
            await state.hub.publish_json({"type": "state", **state.engine.snapshot()})
    return {"ok": True, "settings": saved, "status": status}


@app.post("/api/mock/reshuffle")
async def mock_reshuffle() -> dict:
    reshape = getattr(state.device, "reshuffle", None)
    if not callable(reshape):
        raise HTTPException(status_code=400, detail="mock backend is not active")
    status = await asyncio.to_thread(reshape)
    if state.engine is not None:
        with contextlib.suppress(Exception):
            await state.hub.publish_json({"type": "state", **state.engine.snapshot()})
    return {"ok": True, "status": status}


@app.get("/api/clients")
async def connected_clients() -> list[dict]:
    return [
        {
            "address": client.address,
            "connected_at": client.connected_at.isoformat(),
        }
        for client in sorted(state.hub.clients, key=lambda item: item.connected_at)
    ]


@app.get("/api/profile")
async def get_profile() -> dict:
    assert state.engine is not None
    return state.engine.profile.model_dump(mode="json")


@app.post("/api/profile")
async def set_profile(profile: ScanProfile) -> dict:
    assert state.engine is not None
    state.engine.set_profile(profile)
    save_profile(profile)
    await state.hub.publish_json(
        {"type": "profile", "profile": profile.model_dump(mode="json")}
    )
    return profile.model_dump(mode="json")


@app.get("/api/recordings")
async def list_recordings(
    since_ms: int = 0,
    since: str | None = None,
    limit: int = 200,
) -> list[dict]:
    assert state.storage is not None
    if since:
        try:
            since_ms = int(datetime.fromisoformat(since.replace("Z", "+00:00")).timestamp() * 1000)
        except ValueError:
            raise HTTPException(status_code=400, detail="invalid 'since' timestamp")
    rows = await asyncio.to_thread(state.storage.list, since_ms or None, limit)
    return [public_recording(r) for r in rows]


@app.get("/api/recordings/{rec_id}")
async def get_recording(rec_id: str) -> dict:
    assert state.storage is not None
    rec = await asyncio.to_thread(state.storage.get, rec_id)
    if rec is None:
        raise HTTPException(status_code=404, detail="recording not found")
    return public_recording(rec)


@app.delete("/api/recordings/{rec_id}")
async def delete_recording(rec_id: str) -> dict:
    assert state.storage is not None
    ok = await asyncio.to_thread(state.storage.delete, rec_id)
    if not ok:
        raise HTTPException(status_code=404, detail="recording not found")
    return {"deleted": rec_id}


def _serve_audio(path: Path, request: Request) -> Response:
    if not path.exists():
        raise HTTPException(status_code=404, detail="audio file missing")
    size = path.stat().st_size
    rng = request.headers.get("range")
    if not rng:
        return FileResponse(path, media_type="audio/wav", filename=path.name)

    try:
        _, _, spec = rng.partition("=")
        start_s, _, end_s = spec.partition("-")
        start = int(start_s) if start_s else 0
        end = int(end_s) if end_s else size - 1
        start = max(0, start)
        end = min(size - 1, end)
        if start > end:
            raise ValueError
    except ValueError:
        raise HTTPException(status_code=416, detail="invalid range") from None

    with open(path, "rb") as fh:
        fh.seek(start)
        data = fh.read(end - start + 1)
    return Response(
        content=data,
        status_code=206,
        media_type="audio/wav",
        headers={
            "Content-Range": f"bytes {start}-{end}/{size}",
            "Accept-Ranges": "bytes",
            "Content-Length": str(len(data)),
        },
    )


@app.get("/api/recordings/{rec_id}/audio")
async def recording_audio(rec_id: str, request: Request) -> Response:
    assert state.storage is not None
    rec = await asyncio.to_thread(state.storage.get, rec_id)
    if rec is None:
        raise HTTPException(status_code=404, detail="recording not found")
    return _serve_audio(Path(rec.path), request)


# --------------------------------------------------------------------------
# Offline IQ file analysis (upload once, then fetch frames/audio/scan)
# --------------------------------------------------------------------------
@app.post("/api/iq/open")
async def iq_open(
    request: Request,
    name: str = "capture.iq",
    format: str = "auto",
    sample_rate: int = 2_400_000,
    center_freq: float = 0.0,
) -> dict:
    token, path = iq_engine.new_upload_path(config.DATA_DIR, name)
    total = 0
    try:
        with path.open("wb") as fh:
            async for chunk in request.stream():
                if not chunk:
                    continue
                total += len(chunk)
                if total > iq_engine.MAX_UPLOAD_BYTES:
                    raise HTTPException(status_code=413, detail="IQ file is too large")
                await asyncio.to_thread(fh.write, chunk)
        if total <= 0:
            raise HTTPException(status_code=400, detail="empty IQ file")
        sess = await asyncio.to_thread(
            iq_engine.register_upload,
            token,
            path,
            name,
            format,
            int(sample_rate),
            float(center_freq or 0.0),
        )
        log.info(
            "IQ opened: %s (%s, %.3f MS/s, %.2f s, center=%.6f MHz)",
            sess.name,
            sess.format,
            sess.sample_rate / 1e6,
            sess.duration_s,
            sess.center_freq / 1e6,
        )
        return sess.to_json()
    except HTTPException:
        path.unlink(missing_ok=True)
        raise
    except Exception as exc:  # noqa: BLE001
        path.unlink(missing_ok=True)
        raise HTTPException(status_code=400, detail=str(exc)) from exc


# --------------------------------------------------------------------------
# Live IQ recordings (raw cu8 from the receiver stream)
# --------------------------------------------------------------------------
@app.post("/api/iq/record/start")
async def iq_record_start(
    seconds: float | None = None,
    device_id: str | None = None,
    device_ids: str | None = None,
) -> dict:
    assert state.engine is not None
    try:
        info = state.engine.start_iq_recording(
            seconds,
            device_id=device_id,
            device_ids=device_ids,
        )
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    return info


@app.get("/api/iq/record/devices")
async def iq_record_devices() -> dict:
    assert state.engine is not None
    return {"devices": state.engine.iq_record_devices()}


@app.post("/api/iq/record/stop")
async def iq_record_stop() -> dict:
    assert state.engine is not None
    metas = state.engine.stop_iq_recordings()
    return {
        "stopped": bool(metas),
        "recording": metas[0] if metas else None,
        "recordings": metas,
    }


@app.get("/api/iq/record/status")
async def iq_record_status() -> dict:
    assert state.engine is not None
    return state.engine.iq_recording_status()


@app.get("/api/iq/recordings")
async def iq_recordings() -> list[dict]:
    return await asyncio.to_thread(
        iq_engine.list_recordings, config.DATA_DIR, config.IQ_RECORDINGS_DIR
    )


@app.get("/api/iq/recordings_dir")
async def iq_recordings_dir() -> dict:
    return {
        "path": str(config.IQ_RECORDINGS_DIR),
        "custom": bool(str(config._config.get("iq_recordings_dir") or "").strip()),
    }


@app.post("/api/iq/recordings_dir")
async def iq_recordings_dir_set(path: str = "") -> dict:
    assert state.engine is not None
    if state.engine.iq_recording_status().get("active"):
        raise HTTPException(status_code=409, detail="Спочатку зупиніть запис IQ")
    try:
        resolved = await asyncio.to_thread(config.save_iq_recordings_dir, path)
    except (OSError, ValueError) as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    return {"path": str(resolved), "custom": bool(str(path or "").strip())}


@app.post("/api/iq/recordings/upload")
async def iq_recording_upload(
    request: Request,
    name: str = "recording.cu8",
    id: str = "",
    sample_rate: float = 2_400_000.0,
    center_freq: float = 0.0,
    mode: str = "nfm",
    offset_hz: float = 0.0,
    bandwidth_hz: float = 0.0,
    fft: int = 1024,
    avg: int = 8,
    flatten: bool = False,
    created_at: str = "",
    device_id: str = "",
    device_name: str = "",
) -> dict:
    if not (float(sample_rate) >= 8000.0):
        raise HTTPException(status_code=400, detail="invalid sample_rate")
    target = await asyncio.to_thread(
        iq_engine.prepare_recording_import,
        config.DATA_DIR, config.IQ_RECORDINGS_DIR, name, id,
    )
    total = 0
    try:
        with target["tmp_path"].open("wb") as fh:
            async for chunk in request.stream():
                if not chunk:
                    continue
                total += len(chunk)
                if total > iq_engine.MAX_UPLOAD_BYTES:
                    raise HTTPException(status_code=413, detail="IQ file is too large")
                await asyncio.to_thread(fh.write, chunk)
        if total < 32:
            raise HTTPException(status_code=400, detail="empty IQ file")
        os.replace(target["tmp_path"], target["final_path"])
        samples = total // 2
        meta = {
            "id": target["id"],
            "name": target["file"],
            "file": target["file"],
            "format": "cu8",
            "sample_rate": float(sample_rate),
            "center_freq": float(center_freq),
            "freq_low_hz": float(center_freq) - float(sample_rate) / 2.0,
            "freq_high_hz": float(center_freq) + float(sample_rate) / 2.0,
            "mode": str(mode or "nfm").strip().lower() or "nfm",
            "offset_hz": float(offset_hz),
            "bandwidth_hz": float(bandwidth_hz),
            "fft": int(fft),
            "avg": int(avg),
            "flatten": bool(flatten),
            "flatten_ver": 2,
            "samples": samples,
            "size_bytes": total,
            "duration_s": samples / float(sample_rate),
            "created_at": str(created_at or datetime.now(timezone.utc).isoformat()),
            "device_id": str(device_id or ""),
            "device_name": str(device_name or ""),
        }
        target["meta_path"].write_text(
            json.dumps(meta, ensure_ascii=False, indent=2) + "\n", "utf-8"
        )
        return meta
    except HTTPException:
        target["tmp_path"].unlink(missing_ok=True)
        raise
    except Exception as exc:  # noqa: BLE001
        target["tmp_path"].unlink(missing_ok=True)
        raise HTTPException(status_code=500, detail=str(exc)) from exc


@app.get("/api/iq/recordings/{rec_id}/file")
async def iq_recording_file(rec_id: str) -> FileResponse:
    try:
        path = await asyncio.to_thread(
            iq_engine.recording_file_path, config.DATA_DIR, rec_id, config.IQ_RECORDINGS_DIR
        )
    except FileNotFoundError as exc:
        raise HTTPException(status_code=404, detail=str(exc)) from exc
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    return FileResponse(path, media_type="application/octet-stream", filename=path.name)


@app.post("/api/iq/recordings/{rec_id}/open")
async def iq_recording_open(rec_id: str) -> dict:
    try:
        sess = await asyncio.to_thread(
            iq_engine.open_recording, config.DATA_DIR, rec_id, config.IQ_RECORDINGS_DIR
        )
    except FileNotFoundError as exc:
        raise HTTPException(status_code=404, detail=str(exc)) from exc
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    return sess.to_json()


@app.delete("/api/iq/recordings/{rec_id}")
async def iq_recording_delete(rec_id: str) -> dict:
    try:
        ok = await asyncio.to_thread(
            iq_engine.delete_recording, config.DATA_DIR, rec_id, config.IQ_RECORDINGS_DIR
        )
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    if not ok:
        raise HTTPException(status_code=404, detail="IQ recording not found")
    return {"deleted": rec_id}


def _iq_session_or_404(iq_id: str) -> iq_engine.IqFile:
    sess = iq_engine.get_session(iq_id)
    if sess is None:
        raise HTTPException(status_code=404, detail="IQ session not found")
    return sess


@app.get("/api/iq/{iq_id}")
async def iq_info(iq_id: str) -> dict:
    return _iq_session_or_404(iq_id).to_json()


@app.delete("/api/iq/{iq_id}")
async def iq_close(iq_id: str) -> dict:
    ok = iq_engine.close_session(iq_id)
    if not ok:
        raise HTTPException(status_code=404, detail="IQ session not found")
    return {"closed": iq_id}


@app.get("/api/iq/{iq_id}/spectrum")
async def iq_spectrum(
    iq_id: str,
    time: float = 0.0,
    fft: int = 1024,
    avg: int = iq_engine.DEFAULT_WATERFALL_AVG,
    flatten: bool = False,
) -> dict:
    sess = _iq_session_or_404(iq_id)
    try:
        return await asyncio.to_thread(
            iq_engine.spectrum_frame, sess, time, fft, avg, flatten
        )
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc


@app.get("/api/iq/{iq_id}/waterfall")
async def iq_waterfall(
    iq_id: str,
    rows: int = 256,
    fft: int = 1024,
    avg: int = iq_engine.DEFAULT_WATERFALL_AVG,
    flatten: bool = False,
) -> dict:
    sess = _iq_session_or_404(iq_id)
    try:
        return await asyncio.to_thread(
            iq_engine.waterfall_frame, sess, rows, fft, avg, flatten
        )
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc


@app.get("/api/iq/{iq_id}/audio")
async def iq_audio(
    iq_id: str,
    start: float = 0.0,
    duration: float = 1.0,
    offset: float = 0.0,
    mode: str = "nfm",
    bw: float | None = None,
) -> Response:
    sess = _iq_session_or_404(iq_id)
    try:
        if iq_engine.is_digital_mode(mode):
            pcm = await iq_engine.demod_chunk_digital(
                sess, start, duration, offset, mode, bw
            )
        else:
            pcm = await asyncio.to_thread(
                iq_engine.demod_chunk, sess, start, duration, offset, mode, bw
            )
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    return Response(
        content=pcm,
        media_type="application/octet-stream",
        headers={
            "X-Audio-Sample-Rate": str(iq_engine.OUTPUT_SR),
            "X-Audio-Samples": str(len(pcm) // 2),
            "Cache-Control": "no-store",
        },
    )


@app.get("/api/iq/{iq_id}/scan")
async def iq_scan(iq_id: str, fft: int = 4096, threshold_db: float = 10.0) -> dict:
    sess = _iq_session_or_404(iq_id)
    try:
        return await asyncio.to_thread(
            iq_engine.scan_file, sess, int(fft), float(threshold_db)
        )
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc


# --------------------------------------------------------------------------
# WebSocket
# --------------------------------------------------------------------------
async def _broadcast_record_filter() -> None:
    await state.hub.publish_json(
        {
            "type": "record_filter",
            "filter": config.record_filter(),
            "builtins": config.record_filter_builtins(),
            "presets": config.record_filter_presets(),
        }
    )


async def _handle_ws(msg: dict, client: Client | None = None) -> None:
    assert state.engine is not None
    engine = state.engine
    kind = msg.get("type")

    if kind == "spectrum_subscribe":
        if client is not None:
            value = msg.get("on", msg.get("enabled", True))
            client.wants_spectrum = bool(value)
        return
    if kind == "start":
        await engine.start()
    elif kind == "stop":
        await engine.stop()
    elif kind == "stop_scan":
        await engine.stop_scan()
        await state.hub.publish_json({"type": "state", **engine.snapshot()})
    elif kind == "tune":
        try:
            freq = int(msg["freq"])
            mode = str(msg.get("mode", "nfm"))
        except (KeyError, TypeError, ValueError):
            await state.hub.publish_json({"type": "error", "message": "bad tune request"})
            return
        await engine.tune(freq, mode)
    elif kind == "mode":
        if await engine.set_mode(msg.get("mode")):
            await state.hub.publish_json({"type": "state", **engine.snapshot()})
    elif kind == "device_config":
        dev_id = msg.get("id") or msg.get("device_id")
        handled = False
        if msg.get("role") is not None or msg.get("sample_rate", msg.get("rate")) is not None:
            if await engine.set_device_config(
                dev_id,
                role=msg.get("role"),
                sample_rate=msg.get("sample_rate", msg.get("rate")),
            ):
                handled = True
        lna = msg.get("lna_gain", msg.get("lna_db"))
        vga = msg.get("vga_gain", msg.get("vga_db"))
        amp = msg.get("amp", msg.get("amp_enabled"))
        if lna is not None or vga is not None or amp is not None:
            setter = getattr(engine.device, "set_device_gain_profile", None)
            if callable(setter):
                result = setter(
                    dev_id,
                    lna_db=lna, vga_db=vga,
                    amp=None if amp is None else bool(amp),
                )
                if inspect.isawaitable(result):
                    result = await result
                if result:
                    handled = True
        for option_key in (
            "ppm", "bias_tee", "offset_tuning", "direct_sampling",
            "digital_agc", "baseband_filter_hz", "antenna",
            "wire_format", "num_recv_frames", "recv_frame_size",
            "master_clock_rate", "clock_source", "time_source",
        ):
            if option_key not in msg:
                continue
            setter = getattr(engine.device, "set_device_option", None)
            if not callable(setter):
                continue
            result = setter(dev_id, option_key, msg.get(option_key))
            if inspect.isawaitable(result):
                result = await result
            if result:
                handled = True
        if handled:
            await state.hub.publish_json({"type": "state", **engine.snapshot()})
    elif kind == "record":
        await engine.set_manual_record(bool(msg.get("on", True)))
    elif kind == "spectrum_config":
        if msg.get("fft") is not None:
            engine.set_spectrum_bins(msg.get("fft"))
        engine.set_waterfall_config(avg=msg.get("avg"), flatten=msg.get("flatten"))
        if msg.get("fps") is not None:
            engine.set_spectrum_fps(msg.get("fps"))
        if any(
            msg.get(key) is not None
            for key in (
                "window", "filter_window", "order", "filter_order",
                "audio", "filter_audio",
            )
        ):
            engine.set_channel_filter(
                window=msg.get("window", msg.get("filter_window")),
                order=msg.get("order", msg.get("filter_order")),
                audio=msg.get("audio", msg.get("filter_audio")),
            )
        await state.hub.publish_json({"type": "state", **engine.snapshot()})
    elif kind == "bandwidth":
        if engine.set_bandwidth(msg.get("hz"), mode=msg.get("mode")):
            await state.hub.publish_json({"type": "state", **engine.snapshot()})
    elif kind == "multi_overlap":
        if await engine.set_multi_overlap(msg.get("percent", msg.get("overlap_percent"))):
            await state.hub.publish_json({"type": "state", **engine.snapshot()})
    elif kind == "sample_rate":
        if await engine.set_sample_rate(msg.get("hz")):
            await state.hub.publish_json({"type": "state", **engine.snapshot()})
    elif kind == "wideband_config":
        if engine.set_wideband_config(
            channels=msg.get("channels", msg.get("wideband_scan_channels")),
            dwell_ms=msg.get("dwell_ms", msg.get("wideband_scan_dwell_ms")),
            tile_percent=msg.get("tile_percent", msg.get("wideband_tile_percent")),
            nearest_peak=msg.get("nearest_peak", msg.get("wideband_nearest_peak")),
        ):
            await state.hub.publish_json({"type": "state", **engine.snapshot()})
    elif kind == "ignore_freq":
        raw_ignored = msg.get("ignored", True)
        if isinstance(raw_ignored, str):
            ignored = raw_ignored.strip().lower() not in ("0", "false", "no", "off")
        else:
            ignored = bool(raw_ignored)
        if engine.set_ignored_freq(msg.get("freq"), ignored):
            save_profile(engine.profile)
            await state.hub.publish_json(
                {"type": "profile", "profile": engine.profile.model_dump(mode="json")}
            )
        else:
            await state.hub.publish_json(
                {"type": "error", "message": "invalid ignore_freq request"}
            )
    elif kind == "noise_gate":
        value = bool(msg.get("on", True))
        config.NOISE_GATE = value
        config.save_receiver_settings({"noise_gate": value})
        await state.hub.publish_json({"type": "state", **engine.snapshot()})
    elif kind == "record_filter":
        data = msg.get("filter")
        if not isinstance(data, dict):
            await state.hub.publish_json(
                {"type": "error", "message": "invalid record_filter request"}
            )
            return
        try:
            config.save_record_filter(data)
        except Exception as exc:  # noqa: BLE001
            await state.hub.publish_json(
                {"type": "error", "message": f"cannot save record_filter: {exc}"}
            )
            return
        await _broadcast_record_filter()
        await state.hub.publish_json({"type": "state", **engine.snapshot()})
    elif kind == "record_filter_preset":
        name = str(msg.get("name") or "").strip()
        data = msg.get("filter")
        if not name or not isinstance(data, dict):
            await state.hub.publish_json(
                {"type": "error", "message": "invalid record_filter_preset request"}
            )
            return
        try:
            config.save_record_filter_preset(name, data)
        except Exception as exc:  # noqa: BLE001
            await state.hub.publish_json(
                {"type": "error", "message": f"cannot save preset: {exc}"}
            )
            return
        await _broadcast_record_filter()
    elif kind == "record_filter_preset_delete":
        config.delete_record_filter_preset(str(msg.get("name") or ""))
        await _broadcast_record_filter()
    elif kind == "offset":
        await engine.set_offset(msg.get("hz"))
    elif kind == "gain":
        if await engine.set_gain(msg.get("db")):
            await state.hub.publish_json({"type": "state", **engine.snapshot()})
    elif kind == "profile":
        try:
            profile = ScanProfile.model_validate(msg.get("profile"))
        except Exception as exc:  # noqa: BLE001
            await state.hub.publish_json(
                {"type": "error", "message": f"invalid profile: {exc}"}
            )
            return
        engine.set_profile(profile)
        save_profile(profile)
        await state.hub.publish_json(
            {"type": "profile", "profile": profile.model_dump(mode="json")}
        )
    elif kind == "status":
        await state.hub.publish_json({"type": "state", **engine.snapshot()})
    elif kind == "uvd_status":
        await state.hub.publish_json({"type": "uvd", "uvd": engine.uvd_snapshot()})
    elif kind in ("ping", "hello"):
        return
    else:
        await state.hub.publish_json(
            {"type": "warn", "message": f"unknown message type: {kind!r}"}
        )


@app.websocket("/ws")
async def websocket_endpoint(ws: WebSocket) -> None:
    await ws.accept()
    client = Client(ws)
    client.task = asyncio.create_task(client.sender(), name="ws-sender")
    state.hub.add(client)

    assert state.engine is not None
    assert state.storage is not None
    client.send_json(
        {
            "type": "hello",
            "server": "sdrscan",
            "version": __version__,
            "device": state.device.info.model_dump(),
            "devices": state.engine.devices_snapshot().get("devices", []),
            "profile": state.engine.profile.model_dump(mode="json"),
            "state": state.engine.snapshot(),
            "recordings_total": state.storage.count(),
            "record_filter": config.record_filter(),
            "record_filter_builtins": config.record_filter_builtins(),
            "record_filter_presets": config.record_filter_presets(),
        }
    )

    try:
        while True:
            raw = await ws.receive_text()
            try:
                msg = json.loads(raw)
            except json.JSONDecodeError:
                continue
            if isinstance(msg, dict):
                await _handle_ws(msg, client)
    except _WS_CLOSED_ERRORS:
        pass
    except Exception:  # noqa: BLE001
        log.exception("websocket error")
    finally:
        state.hub.discard(client)
        client.close()


# --------------------------------------------------------------------------
# There is no web client. These two routes only clean up browsers that still
# have the old PWA cached; they can be deleted after all clients update.
# --------------------------------------------------------------------------
_SW_CLEANUP = """
self.addEventListener('install', () => self.skipWaiting());
self.addEventListener('activate', (event) => {
  event.waitUntil((async () => {
    const keys = await caches.keys();
    await Promise.all(keys.map((key) => caches.delete(key)));
    await self.registration.unregister();
  })());
});
"""


@app.get("/sw.js", include_in_schema=False)
async def service_worker_cleanup() -> Response:
    return Response(
        content=_SW_CLEANUP,
        media_type="application/javascript",
        headers={
            "Cache-Control": "no-store, max-age=0",
            "Clear-Site-Data": '"cache", "storage"',
        },
    )


@app.get("/", include_in_schema=False)
@app.get("/index.html", include_in_schema=False)
async def no_web_interface() -> Response:
    return Response(
        content="SDR Scan: web interface removed. Use the native client.",
        status_code=410,
        media_type="text/plain; charset=utf-8",
        headers={
            "Cache-Control": "no-store",
            "Clear-Site-Data": '"cache", "storage"',
        },
    )


if __name__ == "__main__":
    import uvicorn

    uvicorn.run(app, host=config.HOST, port=config.PORT, log_level="warning")
