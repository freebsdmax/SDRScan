# SPDX-License-Identifier: GPL-3.0-or-later
"""Pure-Python helpers for the GTK4 server window (no gi/GTK imports)."""
from __future__ import annotations

import json
import os
import re
import socket
from pathlib import Path

DEFAULT_CONFIG: dict = {
    "host": "0.0.0.0",
    "port": 47391,
    "backend": "auto",
    "server_engine": "rust",
    "rtl_tcp_host": "127.0.0.1",
    "rtl_tcp_port": 1234,
    "rtl_sample_rate": 240000,
    "rtl_gain": "auto",
    "auto_rtl_tcp": True,
    "rtl_tcp_exe": "",
    "multi_overlap_percent": 25.0,
    "sdrplay_serial": "",
    "sdrplay_sample_rate": 2400000,
    "sdrplay_ppm": 0.0,
    "fobos_serial": "",
    "fobos_sample_rate": 8000000,
    "hackrf_serial": "",
    "hackrf_sample_rate": 8000000,
    "b200_serial": "",
    "b200_sample_rate": 8000000,
    "b200_antenna": "",
    "b200_args": "",
    "b200_wire_format": "",
    "noise_gate": True,
    "data_dir": "",
    "iq_recordings_dir": "",
    "retention_hours": 72,
    "max_record_seconds": 300,
    "dsd_trunking": True,
    "dsd_channel_map": "",
    "dsd_group_list": "",
    "spectrum_fft": 1024,
    "sample_rate": 2400000,
    "bandwidth_by_mode": {"wfm": 200000, "dmr": 12500, "nxdn": 8000, "nxdn96": 12500},
    "spectrum_avg": 8,
    "spectrum_flatten": False,
    "spectrum_fps": "30",
    "channel_filter_window": "blackman-harris-4",
    "channel_filter_order": 0,
    "filter_audio": True,
}

_LOG_PREFIX = re.compile(r"^\d{4}-\d{2}-\d{2} \d{2}:\d{2}:\d{2},\d{3}\s+")


def read_json_file(path: str | Path, default=None):
    try:
        return json.loads(Path(path).read_text("utf-8"))
    except Exception:  # noqa: BLE001
        return default


def load_config(path: str | Path) -> dict:
    raw = read_json_file(path, {})
    config = dict(DEFAULT_CONFIG)
    if isinstance(raw, dict):
        config.update(raw)
    return config


def _parse_int(text, fallback: int) -> int:
    try:
        return int(str(text).strip())
    except (TypeError, ValueError):
        return fallback


def _parse_float(text, fallback: float) -> float:
    try:
        return float(str(text).strip().replace(",", "."))
    except (TypeError, ValueError):
        return fallback


def build_config(current: dict, form: dict) -> tuple[dict, list[str]]:
    """Merge the settings form into the existing config.

    ``current`` is kept as the base so keys owned by the server core
    (FFT, bandwidths, SDRplay options, DSD paths, ...) are never lost.
    Returns (config, errors); config is only meaningful when errors is empty.
    """
    errors: list[str] = []
    config = dict(DEFAULT_CONFIG)
    config.update(current or {})

    port = _parse_int(form.get("port", config.get("port", 47391)), -1)
    if not (1 <= port <= 65535):
        errors.append("Некоректний порт сервера (1–65535).")
    else:
        config["port"] = port

    host = str(form.get("host", config.get("host", "0.0.0.0")) or "").strip()
    config["host"] = host or "0.0.0.0"

    engine = str(form.get("server_engine", config.get("server_engine", "rust")) or "rust").strip().lower()
    if engine not in ("rust", "python"):
        engine = "rust"
    config["server_engine"] = engine

    demo = bool(form.get("demo", False))
    old_backend = str(config.get("backend") or "auto").strip().lower()
    if demo:
        config["backend"] = "mock"
    elif old_backend in ("mock", ""):
        config["backend"] = "auto"

    rtl_port = _parse_int(form.get("rtl_tcp_port", 1234), 1234)
    if not (1 <= rtl_port <= 65535):
        rtl_port = 1234
    config["rtl_tcp_port"] = rtl_port

    gain = str(form.get("rtl_gain", "auto") or "").strip()
    config["rtl_gain"] = gain or "auto"

    overlap = _parse_float(form.get("multi_overlap_percent", 25), 25.0)
    config["multi_overlap_percent"] = max(0.0, min(50.0, overlap))

    retention = _parse_int(form.get("retention_hours", 72), 72)
    if retention < 1:
        retention = 72
    config["retention_hours"] = retention

    max_record = _parse_int(form.get("max_record_seconds", 300), 300)
    if max_record < 1:
        max_record = 300
    config["max_record_seconds"] = max_record

    config["data_dir"] = str(form.get("data_dir", "") or "").strip()
    config["iq_recordings_dir"] = str(form.get("iq_recordings_dir", "") or "").strip()
    config["fobos_serial"] = str(form.get("fobos_serial", config.get("fobos_serial", "")) or "").strip()
    fobos_rate = _parse_int(form.get("fobos_sample_rate", config.get("fobos_sample_rate", 8000000)), 8000000)
    if fobos_rate < 8_000_000 or fobos_rate > 64_000_000:
        fobos_rate = 8000000
    config["fobos_sample_rate"] = fobos_rate
    config["hackrf_serial"] = str(form.get("hackrf_serial", config.get("hackrf_serial", "")) or "").strip()
    hackrf_rate = _parse_int(form.get("hackrf_sample_rate", config.get("hackrf_sample_rate", 8000000)), 8000000)
    if hackrf_rate < 2_000_000 or hackrf_rate > 20_000_000:
        hackrf_rate = 8000000
    config["hackrf_sample_rate"] = hackrf_rate
    config["b200_serial"] = str(form.get("b200_serial", config.get("b200_serial", "")) or "").strip()
    b200_rate = _parse_int(form.get("b200_sample_rate", config.get("b200_sample_rate", 8000000)), 8000000)
    if b200_rate < 1_000_000 or b200_rate > 56_000_000:
        b200_rate = 8000000
    config["b200_sample_rate"] = b200_rate
    b200_antenna = str(form.get("b200_antenna", config.get("b200_antenna", "")) or "").strip()
    config["b200_antenna"] = b200_antenna if b200_antenna in ("", "TX/RX", "RX2") else ""
    config["b200_args"] = str(form.get("b200_args", config.get("b200_args", "")) or "").strip()
    b200_wire = str(form.get("b200_wire_format", config.get("b200_wire_format", "")) or "").strip().lower()
    config["b200_wire_format"] = b200_wire if b200_wire in ("", "sc16", "sc12", "sc8") else ""
    return config, errors


def write_config_atomic(path: str | Path, config: dict) -> None:
    target = Path(path)
    target.parent.mkdir(parents=True, exist_ok=True)
    tmp = target.with_suffix(target.suffix + ".tmp")
    tmp.write_text(json.dumps(config, indent=2, ensure_ascii=False) + "\n", "utf-8")
    os.replace(tmp, target)


def data_dir_for(config: dict, server_dir: str | Path, core_dir: str | Path) -> Path:
    raw = str((config or {}).get("data_dir") or "").strip()
    if not raw:
        return (Path(server_dir) / "data").resolve()
    path = Path(raw).expanduser()
    if not path.is_absolute():
        path = Path(core_dir) / path
    return path.resolve()


def profile_path_for(config: dict, server_dir: str | Path, core_dir: str | Path) -> Path:
    return data_dir_for(config, server_dir, core_dir) / "profile.json"


def format_mhz(hz) -> str:
    try:
        value = float(hz)
    except (TypeError, ValueError):
        return "-"
    if value <= 0:
        return "-"
    return f"{value / 1e6:.4f} МГц"


def format_span(hz) -> str:
    try:
        value = float(hz)
    except (TypeError, ValueError):
        return "-"
    if value <= 0:
        return "-"
    return f"{value / 1e6:.2f} МГц"


def _device_text(item: dict, key: str) -> str:
    value = item.get(key)
    return "" if value is None else str(value)


_ROLE_LABELS = {
    "spectrum": "Спектр",
    "scan": "Сканер",
    "both": "Універсальний",
    "uvd": "UVD-декодер",
}

_ACTIVITY_LABELS = {
    "scanning": "Сканує частоти профілю",
    "recording": "Знайшов сигнал — записує",
    "listening": "Ручне прослуховування (VFO)",
    "spectrum": "Тримає панораму / спектр",
    "uvd": "Приймає 740 МГц для UVD-декодера",
    "scan_ready": "Готовий сканувати частоти",
    "standby": "У резерві",
    "waiting": "Очікування підключення",
}


def device_rows(root: dict) -> list[dict]:
    devices = (root or {}).get("devices")
    if not isinstance(devices, list):
        return []
    multi = bool((root or {}).get("multi"))
    rows: list[dict] = []
    for item in devices:
        if not isinstance(item, dict):
            continue
        name = _device_text(item, "name")
        dev_id = _device_text(item, "id")
        driver = _device_text(item, "driver")
        role = _device_text(item, "role")
        work_role = _device_text(item, "work_role").strip().lower()
        activity = _device_text(item, "activity").strip().lower()
        error = _device_text(item, "error")
        connected = item.get("connected", True) is not False
        try:
            desired_rate = float(item.get("desired_rate") or 0)
        except (TypeError, ValueError):
            desired_rate = 0.0
        if driver.lower() == "mock":
            status = "Демо"
            usage = "Демо-режим: синтетичний сигнал (реальні SDR не використовуються)"
        elif work_role in _ROLE_LABELS:
            status = _ROLE_LABELS[work_role]
            if not connected:
                usage = "Очікування підключення" + (" (помилка)" if error else "")
            else:
                usage = _ACTIVITY_LABELS.get(activity, "Підключено")
                if desired_rate > 0:
                    usage += f" · Fs {desired_rate / 1e6:g} MS/s"
        elif not connected:
            status = "Очікування / помилка" if error else "Очікування"
            usage = (
                "Не використовується: пристрій очікує підключення (див. помилку)"
                if error
                else "Не використовується: очікування підключення"
            )
        elif role == "active":
            status = "Активний"
            usage = (
                "Прийом (VFO), сканування, запис"
                if multi
                else "Прийом, сканування, запис, аудіо, спектр"
            )
        else:
            status = "Панорама"
            usage = "Панорама: тільки спектр і водоспад"
        rows.append(
            {
                "name": name or dev_id,
                "id": dev_id,
                "driver": driver,
                "status": status,
                "usage": usage,
                "center": format_mhz(item.get("center_hz")),
                "span": format_span(item.get("span_hz")),
                "error": error,
                "connected": connected,
            }
        )
    return rows


def discovery_summary(root: dict, rows: list[dict], running: bool) -> str:
    if not running:
        return "Сервер зупинено — запустіть сервер, щоб побачити SDR."
    backend = ""
    device = (root or {}).get("device")
    if isinstance(device, dict):
        backend = str(device.get("driver") or "").lower()
    if backend == "mock":
        if not rows:
            return "Демо-режим (емулятор): реальні SDR не використовуються."
        return (
            "Демо-режим (емулятор): реальні SDR не використовуються "
            "(вимкніть «Демо-режим» для реальних пристроїв)."
        )
    connected = sum(1 for row in rows if row.get("connected"))
    waiting = len(rows) - connected
    if not rows:
        return "Пристроїв не виявлено (сервер намагається їх знайти…)."
    if waiting > 0:
        return (
            f"Автовиявлення пристроїв: знайдено {len(rows)}, підключено {connected}, "
            f"очікування {waiting}. Запис/сканування недоступні, поки пристрої "
            "не підключені; демо-режим не вмикається автоматично."
        )
    return (
        f"Автовиявлення пристроїв: знайдено {len(rows)}, підключено {connected}. "
        "Демо-режим не використовується."
    )


def profile_text(profile: dict | None) -> str:
    if not isinstance(profile, dict):
        return "Профіль не завантажено — запустіть сервер або відкрийте його після старту."
    entries = profile.get("entries") if isinstance(profile.get("entries"), list) else []
    lines = [f"Профіль: {profile.get('name') or 'default'}   записів: {len(entries)}", ""]
    for entry in entries:
        if not isinstance(entry, dict):
            continue
        mark = "✓" if entry.get("enabled", True) else "✗"
        kind = str(entry.get("kind") or "freq")
        mode = str(entry.get("mode") or "nfm").upper()
        label = str(entry.get("name") or "")
        if kind == "range":
            try:
                start = float(entry.get("start") or 0) / 1e6
                end = float(entry.get("end") or 0) / 1e6
                step = float(entry.get("step") or 0) / 1000.0
            except (TypeError, ValueError):
                start = end = step = 0.0
            rng = f"{start:.4f}-{end:.4f} МГц, крок {step:.1f} кГц"
        else:
            try:
                freq = float(entry.get("freq") or 0) / 1e6
            except (TypeError, ValueError):
                freq = 0.0
            rng = f"{freq:.4f} МГц"
        lines.append(f"{mark}  {rng}  {mode}  {label}")
    return "\n".join(lines)


def local_ipv4_addresses() -> list[tuple[str, str]]:
    """Return (interface-or-empty, address) for non-loopback IPv4 addresses."""
    found: list[tuple[str, str]] = []
    seen: set[str] = set()

    def add(name: str, address: str) -> None:
        if not address or address in seen:
            return
        if address.startswith("127.") or address.startswith("169.254."):
            return
        seen.add(address)
        found.append((name, address))

    try:
        host = socket.gethostname()
        for info in socket.getaddrinfo(host, None, socket.AF_INET):
            add(host, str(info[4][0]))
    except OSError:
        pass
    try:
        probe = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
        try:
            probe.connect(("8.8.8.8", 80))
            add("", str(probe.getsockname()[0]))
        finally:
            probe.close()
    except OSError:
        pass
    return found


def strip_log_timestamp(line: str) -> str:
    return _LOG_PREFIX.sub("", line or "", count=1)


__all__ = [
    "DEFAULT_CONFIG",
    "build_config",
    "data_dir_for",
    "device_rows",
    "discovery_summary",
    "format_mhz",
    "format_span",
    "load_config",
    "local_ipv4_addresses",
    "profile_path_for",
    "profile_text",
    "read_json_file",
    "strip_log_timestamp",
    "write_config_atomic",
]
