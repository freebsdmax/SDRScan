# SPDX-License-Identifier: GPL-3.0-or-later
"""Entry point called from the Kotlin foreground service."""
from __future__ import annotations

import os
import sys
import threading
from collections import deque

# Must be set before numpy/OpenBLAS is imported (Chaquopy keeps Python alive
# across server Start/Stop, so the first import decides the thread count).
os.environ.setdefault("OPENBLAS_NUM_THREADS", "1")
os.environ.setdefault("OMP_NUM_THREADS", "1")
os.environ.setdefault("MKL_NUM_THREADS", "1")

_log: deque[str] = deque(maxlen=600)


class _Tee:
    def __init__(self, stream):
        self.stream = stream

    def write(self, data):
        if not data:
            return
        try:
            self.stream.write(data)
            self.stream.flush()
        except Exception:
            pass
        for line in str(data).splitlines():
            text = line.rstrip()
            if text:
                _log.append(text)

    def flush(self):
        try:
            self.stream.flush()
        except Exception:
            pass

    def isatty(self):
        return False

    def fileno(self):
        try:
            return self.stream.fileno()
        except Exception as exc:  # noqa: BLE001
            raise OSError("no fileno") from exc


sys.stdout = _Tee(sys.stdout)
sys.stderr = _Tee(sys.stderr)

_server = None
_thread = None


def start(data_dir: str, port: int = 47391, backend: str = "mock",
          rtl_host: str = "127.0.0.1", rtl_port: int = 1234,
          rtl_endpoints: str = "", dsd_path: str = "") -> str:
    global _server, _thread
    if _server is not None and not _server.should_exit:
        return "already running"

    endpoint_file = os.path.join(os.path.dirname(os.path.abspath(data_dir)), "rtl_endpoints.txt")
    endpoints = str(rtl_endpoints or "").strip()
    if not endpoints:
        endpoints = f"{rtl_host}:{int(rtl_port)}" if backend == "rtltcp" else ""

    os.environ["SDRSCAN_DATA"] = data_dir
    os.environ["SDRSCAN_BACKEND"] = backend
    os.environ["SDRSCAN_HOST"] = "0.0.0.0"
    os.environ["SDRSCAN_PORT"] = str(int(port))
    os.environ["SDRSCAN_RTL_TCP_HOST"] = rtl_host
    os.environ["SDRSCAN_RTL_TCP_PORT"] = str(int(rtl_port))
    os.environ["SDRSCAN_RTL_TCP_ENDPOINTS"] = endpoints
    os.environ["SDRSCAN_RTL_TCP_ENDPOINTS_FILE"] = endpoint_file
    os.environ["SDRSCAN_RTL_SAMPLE_RATE"] = "240000"
    # DSD-FME is bundled in the APK as libsdr_dsd_fme.so inside
    # nativeLibraryDir (the only app directory Android allows exec()).
    if dsd_path and os.path.isfile(dsd_path):
        os.environ["SDRSCAN_DSD_FME"] = dsd_path
    else:
        os.environ.pop("SDRSCAN_DSD_FME", None)

    # Chaquopy keeps the Python interpreter alive between Start/Stop presses,
    # so app.config would otherwise keep the values from the first start.
    # Re-importing the package is not an option (pydantic v1 rejects the second
    # definition of the same validator), so patch the live module instead.
    import importlib
    app_config = importlib.import_module("app.config")
    app_config.BACKEND = backend
    app_config.RTL_TCP_HOST = rtl_host
    app_config.RTL_TCP_PORT = int(rtl_port)
    app_config.RTL_TCP_ENDPOINTS = endpoints
    app_config.RTL_TCP_ENDPOINTS_FILE = endpoint_file
    app_config.RTL_SAMPLE_RATE = 240000

    import uvicorn
    from app.main import app

    config = uvicorn.Config(
        app,
        host="0.0.0.0",
        port=int(port),
        log_level="warning",
        ws="wsproto",
    )
    _server = uvicorn.Server(config)
    _thread = threading.Thread(target=_server.run, name="uvicorn", daemon=True)
    _thread.start()
    return f"started on {port}"


def stop() -> str:
    global _server, _thread
    if _server is not None:
        _server.should_exit = True
        if _thread is not None and _thread.is_alive():
            _thread.join(timeout=5.0)
        _server = None
        _thread = None
    return "stopping"


def is_running() -> bool:
    return _server is not None and not _server.should_exit


def log_text() -> str:
    return "\n".join(list(_log)[-250:])


def clear_log() -> None:
    _log.clear()
