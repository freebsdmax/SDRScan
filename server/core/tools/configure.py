#!/usr/bin/env python3
# SPDX-License-Identifier: GPL-3.0-or-later
"""Interactive local configuration for the SDR Scan server.

Edits server/config.json. Run it on the machine that hosts the server:
    server/windows/configure.ps1
    server/linux/configure.sh
    server/android/configure.sh
"""
from __future__ import annotations

import json
from pathlib import Path

SERVER_DIR = Path(__file__).resolve().parents[2]
CONFIG_PATH = SERVER_DIR / "config.json"

DEFAULTS = {
    "host": "0.0.0.0",
    "port": 47391,
    "backend": "auto",
    "rtl_tcp_host": "127.0.0.1",
    "rtl_tcp_port": 1234,
    "rtl_sample_rate": 240000,
    "data_dir": "",
    "retention_hours": 72,
    "max_record_seconds": 300,
}


def load() -> dict:
    try:
        if CONFIG_PATH.exists():
            raw = json.loads(CONFIG_PATH.read_text("utf-8"))
            if isinstance(raw, dict):
                return {**DEFAULTS, **raw}
    except Exception as exc:  # noqa: BLE001
        print(f"Не вдалось прочитати {CONFIG_PATH}: {exc}")
    return dict(DEFAULTS)


def ask(label: str, current, cast=str):
    while True:
        raw = input(f"{label} [{current}]: ").strip()
        if not raw:
            return current
        try:
            value = cast(raw)
        except ValueError:
            print("  некоректне значення, спробуйте ще раз")
            continue
        if cast is int and value <= 0:
            print("  має бути додатне число")
            continue
        return value


def main() -> None:
    config = load()

    print("== Налаштування сервера SDR Scan ==")
    print(f"Файл: {CONFIG_PATH}")
    print()

    config["host"] = ask("Адреса (0.0.0.0 = усі інтерфейси)", config["host"])
    config["port"] = ask("Порт сервера", config["port"], int)
    config["backend"] = ask("Бекенд (auto/mock/rtltcp)", config["backend"])

    if config["backend"] == "rtltcp":
        config["rtl_tcp_host"] = ask("rtl_tcp хост", config["rtl_tcp_host"])
        config["rtl_tcp_port"] = ask("rtl_tcp порт", config["rtl_tcp_port"], int)

    config["retention_hours"] = ask(
        "Скільки годин тримати записи на сервері", config["retention_hours"], int
    )
    config["max_record_seconds"] = ask(
        "Максимальна тривалість одного запису, с", config["max_record_seconds"], int
    )
    config["data_dir"] = ask(
        "Тека даних (порожньо = за замовчуванням)", config["data_dir"]
    )

    CONFIG_PATH.parent.mkdir(parents=True, exist_ok=True)
    CONFIG_PATH.write_text(json.dumps(config, indent=2) + "\n", "utf-8")

    print()
    print(f"Збережено: {CONFIG_PATH}")
    print("Перезапустіть сервер, щоб зміни набрали чинності.")


if __name__ == "__main__":
    main()
