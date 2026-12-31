#!/usr/bin/env python3
# SPDX-License-Identifier: GPL-3.0-or-later
"""Assembles the user-facing distribution folder <repo>/Дистрибутив.

Layout:
  Дистрибутив/
    ПОЧНІТЬ ЗВІДСИ.txt
    Інструкція_з_налаштування.pdf
    Опис_програми.pdf
    SDRScan-Довідка.chm
    Сервер/{Windows,Linux,Android}/..., README.txt, SHA256.txt
    Клієнт/{Windows,Linux,Android}/..., README.txt, SHA256.txt
    SHA256.txt

Inputs are expected in the standard build locations:
  dist/windows/SDRScan-Server-Setup.exe, SDRScan-Client-Setup.exe
  server/android-app/app/build/outputs/apk/{release/app-release.apk | debug/app-debug.apk}
  client/android/app/build/outputs/apk/{release/app-release.apk | debug/app-debug.apk}
  docs/help/out/*.pdf, *.chm (built by tools/build_docs.py unless --skip-docs)
The Linux tarballs are packed here from the repository sources.

Usage:
  python tools/make_distrib.py [--skip-docs] [--server-apk PATH] [--client-apk PATH]
"""
from __future__ import annotations

import argparse
import datetime
import hashlib
import os
import shutil
import subprocess
import sys
import tarfile
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
DIST = ROOT / "dist"
DISTRIB = ROOT / "Дистрибутив"
DOCS_OUT = ROOT / "docs" / "help" / "out"

VERSION = (ROOT / "VERSION").read_text(encoding="utf-8").strip() if (ROOT / "VERSION").exists() else "0.1.0"
BUILD_DATE = datetime.date.today().strftime("%d.%m.%Y")

SERVER_README = f"""SDR Scan Server {VERSION} — сервер
Дата збірки: {BUILD_DATE}

Повні інструкції: ..\\Інструкція_з_налаштування.pdf та ..\\SDRScan-Довідка.chm
(розділ «Сервер»).

Windows\\SDRScan-Server-Setup.exe
  Інсталятор для Windows 10/11 x64 (~151 МБ).
  Ставить графічне вікно сервера, сам сервер, rtl_tcp, DLL-бібліотеки
  (librtlsdr, libusb), Zadig для RTL-SDR, а також офіційний SDRplay API 3.15
  і драйвери RSP1/RSP1A/RSP1B/RSP2/RSPduo/RSPdx/RSPdxR2 (задача SDRplay
  увімкнена типово).
  Після встановлення: Пуск → «SDR Scan Server».
  Автоматичне виявлення SDR працює завжди: у «Налаштуваннях» є лише галочка
  «Демо-режим (емулятор)» (типово знята). Сервер сам знайде всі RTL-SDR, SDRplay RSP,
  RigExpert Fobos SDR (rev 2.x/3.x/4.x з agile-прошивкою, native libusb)
  та HackRF One (2–20 МГц, native libhackrf),
  запустить rtl_tcp для кожного RTL-SDR і зшие їхні спектри в ширшу панораму
  (2+ приймачі). «Зберегти налаштування» → вкладка «Сервер» → «Запустити».
  Вкладка «Пристрої» показує всі виявлені SDR, стан і що кожен робить зараз.
  Ширина панорами динамічна: витягнули донгл — він одразу виключається зі зшивання
  (один приймач = його повна смуга, напр. 2.4 МГц); вставили назад — сервер сам
  перезапускає rtl_tcp / перевідкриває RSP і знову розширює панораму без перезапуску
  сервера. Якщо сервер стартував з одним донглом, а потім підключили другий RTL-SDR
  або SDRplay RSP — він автоматично знаходиться (кожні 2 с) і додається в панораму.
  Клієнт Windows при втраті зв'язку перепідключається кожні 5 с.
  Перекриття для двох приймачів: "multi_overlap_percent": 25.0 (0–50 %, поле
  «Перекриття панорами, %»); 0 % → 4.32 МГц для 2×RTL 2.4 (але центр ближче до краю).
  Демо-режим вмикається лише галочкою або коли реальних SDR немає; зайнятий пристрій
  показується як «очікування» і не замінюється демо.
  RTL-SDR: один раз замінити драйвер через Zadig (Bulk-In, Interface 0 → WinUSB).
  SDRplay RSP: Zadig не потрібен — API 3.15 і драйвери RSP ставить інсталятор.
  Fobos SDR: драйвер WinUSB (Zadig або офіційний RigExpert); libusb-1.0.dll уже
  в теці сервера; частоти дискретизації 8–50/64 МГц у меню «Огляд» клієнта.
  HackRF One: драйвер WinUSB (Zadig); libhackrf.dll уже в теці сервера;
  частоти дискретизації 2–20 МГц у меню «Огляд» клієнта.
  Типовий порт — 47391. У клієнті IP і порт вводяться окремими полями.

Linux\\sdrscan-server-linux.tar.gz
  Архів для Linux:
    tar xzf sdrscan-server-linux.tar.gz
    cd sdrscan-server-linux/linux
    ./install.sh
    ./run.sh            # Rust ядро типово; auto: RTL-SDR + SDRplay RSP + Fobos SDR + HackRF One
    ./run-python.sh     # явно Python-ядро (якщо потрібне)
    ./run-rtl.sh        # явно RTL-SDR через зовнішній rtl_tcp (127.0.0.1:1234)
    ./run-sdrplay.sh    # явно SDRplay RSP через native API (SDRplay API Linux 3.15)
    ./run-fobos.sh      # явно Fobos SDR через libusb-1.0 (agile firmware)
    ./run-hackrf.sh     # явно HackRF One через libhackrf (2–20 MS/s)
    ./run-mock.sh       # без заліза (емулятор)
  Вікно сервера Qt 6 (як у Windows-сервері; GTK4 — запасне), ядро Rust типово:
    ./install-gui.sh    # Qt 6 / PySide6, значок і .desktop
    ./run-gui.sh        # або ./run-gui.sh --start
  Потрібні python3, python3-venv, libusb-1.0-0, libhackrf0 і пакет rtl-sdr (або SDRplay API
  Linux); для Fobos SDR — udev-правило linux/99-fobos-sdr.rules, для HackRF One —
  linux/99-hackrf.rules; деталі — в інструкції.
  systemd-юніт: linux/sdrscan.service

Android\\SdrScan-Server.apk
  Сервер для Android 8+ (arm64-v8a, x86_64) — З ПІДТРИМКОЮ SDRplay RSP.
  У застосунку називається «SDR Scan Server (SDRplay RSP)».
  Python-сервер, rtl_tcp, librtlsdr, libusb 1.0.27 (libfobosusb.so) і libhackrf
  (libhackrfusb.so) уже всередині — Termux і root не потрібні.
  У APK також вбудовано нативний декодер DSD-FME + mbelib (arm64-v8a, x86_64):
  цифрові режими p25/dmr/nxdn/nxdn96 і транкинг працюють без додаткових програм.
  Python-ядро в APK оновлене: /api/iq/record/devices, мультизапис IQ (device_ids /
  all) із назвами <low>-<high>MHz.cu8, freq_low_hz/freq_high_hz, gain_max_db.
  Донгл підключається через OTG:
    вкладка «Пристрої» → режим «B — librtlsdr через JNI (у процесі)»
    → «Запустити USB» → дозволити доступ до USB (за можливості «Завжди дозволяти»);
    потім вкладка «Сервер» → «Запустити».
  SDRplay RSP стартує автоматично на arm64; RigExpert Fobos SDR (agile-прошивка,
  один приймач) відкривається через OTG вбудованим libusb і працює з тими самими
  високошвидкісним USB-читачем, DSP, зміною частоти дискретизації та IQ-записом,
  що й на Windows/Linux. Частоти дискретизації Fobos 8–50/64 МГц — у «Огляд».
  HackRF One (один приймач) так само відкривається через OTG вбудованим libhackrf;
  частоти 2–20 МГц — у «Огляд».
  Автозапуск після перезавантаження: перемикач «Автозапуск при старті системи»;
  для автоматичного підтвердження USB-діалогу — «Автопідтвердження USB»
  (див. інструкцію: «Дозволити обмежені налаштування» + «Спеціальні можливості»).
  Без донгла можна натиснути «Тест стріму» (синтетичний IQ).

Android\\SdrScan-Server-no-sdrplay.apk
  Сервер для Android 8+ (armeabi-v7a, 32-бітний ARM) — БЕЗ ПІДТРИМКИ SDRplay RSP.
  У застосунку називається «SDR Scan Server (без SDRplay RSP)», версія
  {VERSION}-nosdrplay, окремий пакет com.sdrscan.server.nosdrplay (може стояти
  паралельно зі звичайним сервером). Містить Python-сервер, rtl_tcp, librtlsdr,
  libusb (Fobos) і libhackrf (HackRF One), DSD-FME. Працюють RTL-SDR, Fobos SDR
  і HackRF One через OTG; SDRplay RSP у цій збірці не підтримується (його API
  існує лише для arm64) і не запускається.

Списки частот ProScan (сервер Linux/Windows, клієнт Linux/Windows)
  «Імпорт ProScan…» читає CSV або HTML, експортовані ProScan, і ДОДАЄ нові
  частоти до профілю; «Експорт ProScan…» зберігає профіль у CSV або HTML;
  «Очистити список» видаляє всі точки профілю.

Оновлення: кнопка «⟳ Оновлення» у вікні сервера перевіряє GitHub Releases.
Веб-інтерфейсу немає — сервер обслуговує лише нативні клієнти SDR Scan.
Перевірка: http://IP-сервера:47391/api/health (поле "backend": "multi" для кількох SDR,
"rtltcp", "sdrplay", "fobos", "hackrf" або "mock"; "devices" — склад приймачів).
"""

CLIENT_README = f"""SDR Scan Client {VERSION} — клієнт
Дата збірки: {BUILD_DATE}

Повні інструкції: ..\\Інструкція_з_налаштування.pdf та ..\\SDRScan-Довідка.chm
(розділ «Клієнт»).

Windows\\SDRScan-Client-Setup.exe
  Інсталятор нативного клієнта C# / WPF для Windows 10/11 x64 (~64 МБ).
  Після встановлення: Пуск → «SDR Scan Client».
  У верхньому рядку введіть IP-адресу сервера і порт (типово 47391) окремими
  полями та натисніть «Підключитись». http:// писати не потрібно.
  Кнопка «⟳ Оновлення» перевіряє GitHub Releases.

Linux\\sdrscan-client-linux-qt.tar.gz
  Основний клієнт Linux: Qt 6 / PySide6 (X11 і Wayland):
    tar xzf sdrscan-client-linux-qt.tar.gz
    cd sdrscan-client-linux-qt/sdrscan_qt
    ./install.sh
    ./run.sh
  Ті самі вкладки, що у Windows-клієнта («Сканер», «Спектр», «Пристрої»,
  «UVD-декодер», «Аналіз записів»), безрамкове темне вікно, індикатор
  CPU/RAM/↓↑ з «Диспетчером задач сервера», діалоги «Пропущені частоти…» і
  «Фільтр запису…». Потрібні python3-venv і pip-пакети PySide6, websockets,
  numpy (ставить install.sh).

Linux\\sdrscan-client-linux.tar.gz
  Запасний клієнт GTK4 + GStreamer (до повного переходу на Qt):
    tar xzf sdrscan-client-linux.tar.gz
    cd sdrscan-client-linux/sdrscan_gtk
    ./install.sh
    ./run.sh
  Три вкладки: «Сканер» (стан, скани, Live, частота/крок, ручний запис;
  «▸ Налаштування частот» розгортає профіль, а в згорнутому стані — картки
  серверних і локальних записів), «Спектр» (панорама, водоспад, VFO, смуги,
  поріг, запис IQ, права панель «ВИГЛЯД»; «Огляд» для Fobos — 8–64 МГц),
  «Аналіз записів» (WAV: осцилограма, спектрограма, відтворення, зум; IQ-файли
  та IQ-записи: панорама, водоспад, демодуляція, сканування, керування
  записами, тека IQ; права панель «ВИГЛЯД»). Темна тема з картками як у Windows.
  Потрібні GTK4, PyGObject, GStreamer і python3-numpy (локальний IQ без сервера;
  з підключеним сервером IQ-файл завантажується на сервер). Деталі — в інструкції.

Android\\SdrScan-Client.apk
  Нативний клієнт Kotlin / Jetpack Compose для Android 8+.
  Екран «Сканер» (скани, Live, ручна частота, кроки ◀/▶, ручний запис «● Запис»),
  вкладки «Спектр» (RF gain 0…gain_max_db, IQ-запис з вибором приймачів),
  «Профіль», «Пристрої» (роль, Fs, діапазон, RF gain і апаратні параметри),
  «Записи» (WAV + список IQ-записів сервера), синхронізація записів із сервером.
  Перевірка оновлень: банер при старті та кнопка «⟳ Оновлення» на вкладці «Профіль».

Коротко про роботу
  - У клієнті введіть IP-адресу сервера і порт окремими полями (типово 47391).
  - «▶ Сканувати» — сервер починає обхід профілю частот.
  - Ручна частота: введіть MHz, виберіть режим (для FM-мовлення 88–108 МГц — wfm),
    натисніть «Налаштувати». Кнопки ◀ / ▶ змінюють частоту на крок із поля «кГц».
  - «Live» — слухати ефір наживо.
  - «● Запис» — ручний запис поточної частоти; повторне натискання зупиняє запис.
  - «▸ Налаштування частот» / вкладка «Профіль» (Linux): профіль, пороги, макс. запис,
    смуги за режимами, імпорт/експорт ProScan (CSV/HTML, імпорт додає частоти й
    пропускає дублікати), «Очистити список».
  - «⟳ Синхронізувати» — завантажити записи з сервера; галочка «Видаляти з сервера
    після синхронізації» типово вимкнена.
"""

START_HERE = f"""SDR Scan {VERSION} — дистрибутив
================================

SDR Scan — система автоматичного сканування радіоефіру на RTL-SDR, SDRplay RSP,
RigExpert Fobos SDR і HackRF One: сервер із приймачами шукає, демодулює й записує сигнали, а нативні
клієнти (Windows, Linux, Android) слухають ефір, керують сервером і зберігають записи.

Що в цій теці
-------------
  Інструкція_з_налаштування.pdf   Як встановити й налаштувати сервер із донглом
                                  і клієнт на Windows, Linux та Android.
  Опис_програми.pdf               Призначення, архітектура, можливості,
                                  технології, API і налаштування.
  SDRScan-Довідка.chm             Повна довідка HTML Help (відкрити у Windows
                                  подвійним кліком; містить ті самі розділи).
  Сервер\\                         Сервер: Windows, Linux, Android + README.txt
  Клієнт\\                         Клієнт: Windows, Linux, Android + README.txt
  SHA256.txt                      Контрольні суми всіх файлів дистрибутива.

З чого почати
-------------
  1. Відкрийте «Інструкція_з_налаштування.pdf» → розділ «Швидкий старт».
  2. Встановіть сервер на пристрій, до якого підключено SDR (RTL-SDR / SDRplay RSP /
     Fobos SDR / HackRF One):
       Сервер\\Windows\\SDRScan-Server-Setup.exe
       Сервер\\Linux\\sdrscan-server-linux.tar.gz
       Сервер\\Android\\SdrScan-Server.apk
         — Android 8+ arm64-v8a / x86_64, З підтримкою SDRplay RSP
       Сервер\\Android\\SdrScan-Server-no-sdrplay.apk
         — Android 8+ armeabi-v7a (32-біт), БЕЗ підтримки SDRplay RSP
     Windows/Linux-сервер у типовому режимі auto сам знаходить усі RTL-SDR, SDRplay RSP,
     Fobos SDR і HackRF One; кілька приймачів зшиваються в одну ширшу панораму. Android-сервер
     так само відкриває RTL-SDR, SDRplay RSP (у збірці з SDRplay RSP), Fobos SDR і HackRF One через OTG.
  3. Встановіть клієнт на будь-який пристрій у тій самій мережі:
       Клієнт\\Windows\\SDRScan-Client-Setup.exe
       Клієнт\\Linux\\sdrscan-client-linux-qt.tar.gz
       Клієнт\\Linux\\sdrscan-client-linux.tar.gz
       Клієнт\\Android\\SdrScan-Client.apk
  4. У клієнті введіть IP-адресу сервера і порт 47391 окремими полями
     (без http://) і натисніть «Підключитись» / «On».

Оновлення
---------
  У застосунках є кнопка «⟳ Оновлення» (перевірка нових релізів на GitHub).
  Нові версії публікуються на https://github.com/freebsdmax/SDRScan/releases

Важливо
-------
  * RTL-SDR (Windows): один раз встановіть драйвер WinUSB через Zadig
    (Пуск → SDR Scan Server → Zadig), виберіть Bulk-In, Interface 0 → WinUSB.
  * SDRplay RSP (Windows): драйвер SDRplay API 3.15 уже в інсталяторі сервера
    (задача «SDRplay API 3.15 + RSP driver»); Zadig для RSP не потрібен.
  * Fobos SDR (rev 2.x/3.x/4.x): потрібна agile-прошивка (bcdDevice 0x0101) і драйвер
    WinUSB (Zadig або офіційний RigExpert); у Linux — libusb-1.0-0 + 99-fobos-sdr.rules.
    libusb-1.0.dll уже є в теці Windows-сервера. На Android Fobos працює через OTG
    у нативному APK (вбудований libusb; одночасно один Fobos).
  * HackRF One (USB 1d50:6089): драйвер WinUSB через Zadig; libhackrf.dll уже в теці
    Windows-сервера. У Linux — libhackrf0 + 99-hackrf.rules; на Android — вбудований
    libhackrfusb.so через OTG (одночасно один HackRF), 2–20 МГц у «Огляд».
  * Android-сервер: донгл через OTG; після перезавантаження телефону
    розблокуйте екран — сервер сам підхопить донгл (див. інструкцію).
  * Брандмауер Windows має пропускати TCP 47391 для приватної мережі
    (інсталятор додає таке правило).
  * Веб-інтерфейсу немає — лише нативні клієнти SDR Scan.
  * Автентифікації немає: використовуйте лише в довіреній локальній мережі.
"""


def write_text(path: Path, text: str) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(text, encoding="utf-8-sig", newline="\r\n")


def _add_tar_entry(tar: tarfile.TarFile, source: Path, arcname: str, mode: int) -> None:
    info = tar.gettarinfo(str(source), arcname=arcname)
    info.uid = 0
    info.gid = 0
    info.uname = "root"
    info.gname = "root"
    info.mode = mode
    with source.open("rb") as fh:
        tar.addfile(info, fh)


def _add_dir_entry(tar: tarfile.TarFile, arcname: str) -> None:
    info = tarfile.TarInfo(arcname)
    info.type = tarfile.DIRTYPE
    info.mode = 0o755
    info.uid = 0
    info.gid = 0
    info.uname = "root"
    info.gname = "root"
    tar.addfile(info)


def fresh_linux_server_tarball(dest: Path) -> None:
    dest.parent.mkdir(parents=True, exist_ok=True)
    top = "sdrscan-server-linux"
    with tarfile.open(dest, "w:gz") as tar:
        _add_dir_entry(tar, top)
        _add_tar_entry(tar, ROOT / "LICENSE", f"{top}/LICENSE", 0o644)
        _add_tar_entry(tar, ROOT / "VERSION", f"{top}/VERSION", 0o644)
        _add_tar_entry(tar, ROOT / "THIRD-PARTY-NOTICES.md", f"{top}/THIRD-PARTY-NOTICES.md", 0o644)
        _add_tar_entry(tar, ROOT / "server" / "requirements.txt", f"{top}/requirements.txt", 0o644)
        _add_tar_entry(tar, ROOT / "server" / "config.json", f"{top}/config.json", 0o644)
        _add_dir_entry(tar, f"{top}/core")
        for item in sorted((ROOT / "server" / "core" / "app").rglob("*")):
            if "__pycache__" in item.parts or item.suffix == ".pyc" or not item.is_file():
                continue
            rel = item.relative_to(ROOT / "server" / "core").as_posix()
            _add_tar_entry(tar, item, f"{top}/core/{rel}", 0o644)
        # Optional Rust server binary (built natively on Linux / CI).  Local
        # source-only packaging on another OS simply omits it.
        rust_bin = ROOT / "dist" / "linux" / "rust" / "sdrscan-server-rust"
        if rust_bin.is_file():
            _add_tar_entry(tar, rust_bin, f"{top}/sdrscan-server-rust", 0o755)
        uhd_lib = ROOT / "dist" / "linux" / "uhd" / "sdrscan-uhd.so"
        if uhd_lib.is_file():
            _add_tar_entry(tar, uhd_lib, f"{top}/bin/sdrscan-uhd.so", 0o755)
        uhd_bin = ROOT / "dist" / "linux" / "uhd" / "sdrscan-uhd-bridge"
        if uhd_bin.is_file():
            _add_dir_entry(tar, f"{top}/bin")
            _add_tar_entry(tar, uhd_bin, f"{top}/bin/sdrscan-uhd-bridge", 0o755)
        _add_dir_entry(tar, f"{top}/linux")
        for item in sorted((ROOT / "server" / "linux").iterdir()):
            if not item.is_file():
                continue
            mode = 0o755 if item.suffix == ".sh" else 0o644
            _add_tar_entry(tar, item, f"{top}/linux/{item.name}", mode)
        for gui_name in ("sdrscan_server_gtk", "sdrscan_server_qt"):
            gui_src = ROOT / "server" / "linux" / gui_name
            if not gui_src.is_dir():
                continue
            _add_dir_entry(tar, f"{top}/linux/{gui_name}")
            for item in sorted(gui_src.rglob("*")):
                if not item.is_file() or "__pycache__" in item.parts or item.suffix == ".pyc":
                    continue
                if item.name.startswith(".") and item.suffix not in (".desktop",):
                    continue
                rel = item.relative_to(gui_src).as_posix()
                if rel.startswith(".venv/"):
                    continue
                mode = 0o755 if item.suffix == ".sh" else 0o644
                _add_tar_entry(
                    tar, item, f"{top}/linux/{gui_name}/{rel}", mode
                )
        _add_dir_entry(tar, f"{top}/common")
        _add_tar_entry(
            tar, ROOT / "shared" / "proscan.py", f"{top}/common/proscan.py", 0o644
        )


def fresh_linux_client_tarball(dest: Path) -> None:
    dest.parent.mkdir(parents=True, exist_ok=True)
    top = "sdrscan-client-linux"
    src = ROOT / "client" / "linux" / "sdrscan_gtk"
    with tarfile.open(dest, "w:gz") as tar:
        _add_dir_entry(tar, top)
        _add_tar_entry(tar, ROOT / "LICENSE", f"{top}/LICENSE", 0o644)
        _add_tar_entry(tar, ROOT / "VERSION", f"{top}/VERSION", 0o644)
        _add_tar_entry(tar, ROOT / "THIRD-PARTY-NOTICES.md", f"{top}/THIRD-PARTY-NOTICES.md", 0o644)
        _add_dir_entry(tar, f"{top}/sdrscan_gtk")
        for item in sorted(src.rglob("*")):
            if not item.is_file() or "__pycache__" in item.parts or item.suffix == ".pyc":
                continue
            rel_path = item.relative_to(src)
            if any(part == ".venv" or part.startswith(".") for part in rel_path.parts):
                continue
            rel = rel_path.as_posix()
            mode = 0o755 if item.suffix in (".sh", ".desktop") or item.name == "run.sh" else 0o644
            _add_tar_entry(tar, item, f"{top}/sdrscan_gtk/{rel}", mode)
        _add_dir_entry(tar, f"{top}/common")
        _add_tar_entry(
            tar, ROOT / "shared" / "proscan.py", f"{top}/common/proscan.py", 0o644
        )


def fresh_linux_qt_client_tarball(dest: Path) -> None:
    """Pack the PySide6/Qt 6 Linux client (plus its non-GUI helper modules)."""
    dest.parent.mkdir(parents=True, exist_ok=True)
    top = "sdrscan-client-linux-qt"
    src = ROOT / "client" / "linux" / "sdrscan_qt"
    gtk_src = ROOT / "client" / "linux" / "sdrscan_gtk"
    helpers = (
        "analysis.py", "audio_filter.py", "iq_api.py", "live_filter.py",
        "local_iq.py", "span_menu.py",
    )
    with tarfile.open(dest, "w:gz") as tar:
        _add_dir_entry(tar, top)
        _add_tar_entry(tar, ROOT / "LICENSE", f"{top}/LICENSE", 0o644)
        _add_tar_entry(tar, ROOT / "VERSION", f"{top}/VERSION", 0o644)
        _add_tar_entry(tar, ROOT / "THIRD-PARTY-NOTICES.md", f"{top}/THIRD-PARTY-NOTICES.md", 0o644)
        _add_dir_entry(tar, f"{top}/sdrscan_qt")
        for item in sorted(src.rglob("*")):
            if not item.is_file() or "__pycache__" in item.parts or item.suffix == ".pyc":
                continue
            rel_path = item.relative_to(src)
            if any(part == ".venv" or part.startswith(".") for part in rel_path.parts):
                continue
            rel = rel_path.as_posix()
            mode = 0o755 if item.suffix in (".sh", ".desktop") or item.name == "run.sh" else 0o644
            _add_tar_entry(tar, item, f"{top}/sdrscan_qt/{rel}", mode)
        _add_dir_entry(tar, f"{top}/sdrscan_gtk")
        for name in helpers:
            item = gtk_src / name
            if item.is_file():
                _add_tar_entry(tar, item, f"{top}/sdrscan_gtk/{name}", 0o644)
        _add_dir_entry(tar, f"{top}/common")
        _add_tar_entry(
            tar, ROOT / "shared" / "proscan.py", f"{top}/common/proscan.py", 0o644
        )


def sha256(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as fh:
        for chunk in iter(lambda: fh.read(1 << 20), b""):
            digest.update(chunk)
    return digest.hexdigest()


def write_checksums(base: Path, out_name: str = "SHA256.txt") -> None:
    lines = []
    for item in sorted(p for p in base.rglob("*") if p.is_file()):
        if item.name == out_name:
            continue
        rel = item.relative_to(base).as_posix()
        lines.append(f"{sha256(item)}  {rel}")
    (base / out_name).write_text("\n".join(lines) + "\n", encoding="utf-8", newline="\n")


def copy(src: Path, dst: Path) -> None:
    if not src.exists():
        raise SystemExit(f"missing source file: {src}")
    dst.parent.mkdir(parents=True, exist_ok=True)
    shutil.copy2(src, dst)
    try:
        shown = dst.relative_to(DISTRIB).as_posix()
    except ValueError:
        shown = dst.as_posix()
    print(f"  {shown}  ({dst.stat().st_size / 1e6:.1f} MB)")


def find_apk(
    project_dir: Path,
    env_name: str,
    explicit: str | None,
    candidates: tuple[str, ...] = (),
) -> Path:
    if explicit:
        path = Path(explicit)
        if not path.exists():
            raise SystemExit(f"APK not found: {path}")
        return path
    env_value = os.environ.get(env_name)
    if env_value and Path(env_value).exists():
        return Path(env_value)
    base = project_dir / "app" / "build" / "outputs" / "apk"
    for relative in (*candidates, "release/app-release.apk", "debug/app-debug.apk"):
        candidate = base / relative
        if candidate.exists():
            return candidate
    raise SystemExit(f"APK not found under {base}; build the Android app first")


def main() -> None:
    parser = argparse.ArgumentParser()
    parser.add_argument("--skip-docs", action="store_true", help="use existing docs/help/out")
    parser.add_argument("--server-apk")
    parser.add_argument("--server-no-sdrplay-apk", help="armeabi-v7a server APK without SDRplay RSP")
    parser.add_argument("--client-apk")
    parser.add_argument("--linux-server-tar", help="use this prebuilt Linux server tarball")
    parser.add_argument("--linux-client-tar", help="use this prebuilt Linux client tarball")
    parser.add_argument("--linux-qt-client-tar", help="use this prebuilt Linux Qt client tarball")
    args = parser.parse_args()

    if not args.skip_docs:
        print("== building docs ==")
        subprocess.run([sys.executable, str(ROOT / "tools" / "build_docs.py")], check=True)
    for name in ("Інструкція_з_налаштування.pdf", "Опис_програми.pdf", "SDRScan-Довідка.chm"):
        if not (DOCS_OUT / name).exists():
            raise SystemExit(f"documentation file missing: {DOCS_OUT / name} (run tools/build_docs.py)")

    server_apk = find_apk(
        ROOT / "server" / "android-app",
        "SERVER_APK",
        args.server_apk,
        ("sdrplay/release/app-sdrplay-release.apk", "sdrplay/debug/app-sdrplay-debug.apk"),
    )
    server_no_sdrplay_apk = find_apk(
        ROOT / "server" / "android-app",
        "SERVER_NOSDRPLAY_APK",
        args.server_no_sdrplay_apk,
        ("nosdrplay/release/app-nosdrplay-release.apk", "nosdrplay/debug/app-nosdrplay-debug.apk"),
    )
    client_apk = find_apk(ROOT / "client" / "android", "CLIENT_APK", args.client_apk)
    print(f"server APK (SDRplay RSP): {server_apk}")
    print(f"server APK (no SDRplay RSP): {server_no_sdrplay_apk}")
    print(f"client APK: {client_apk}")

    print("== assembling Дистрибутив ==")
    if DISTRIB.exists():
        shutil.rmtree(DISTRIB)
    DISTRIB.mkdir(parents=True)

    # ---- documentation
    for name in ("Інструкція_з_налаштування.pdf", "Опис_програми.pdf", "SDRScan-Довідка.chm"):
        copy(DOCS_OUT / name, DISTRIB / name)
    write_text(DISTRIB / "ПОЧНІТЬ ЗВІДСИ.txt", START_HERE)
    copy(ROOT / "LICENSE", DISTRIB / "LICENSE")
    copy(ROOT / "THIRD-PARTY-NOTICES.md", DISTRIB / "THIRD-PARTY-NOTICES.md")

    # ---- server
    server = DISTRIB / "Сервер"
    copy(DIST / "windows" / "SDRScan-Server-Setup.exe", server / "Windows" / "SDRScan-Server-Setup.exe")
    linux_server_tar = server / "Linux" / "sdrscan-server-linux.tar.gz"
    if args.linux_server_tar:
        copy(Path(args.linux_server_tar), linux_server_tar)
    else:
        fresh_linux_server_tarball(linux_server_tar)
        print(f"  Сервер/Linux/sdrscan-server-linux.tar.gz  ({linux_server_tar.stat().st_size / 1e6:.2f} MB)")
    copy(server_apk, server / "Android" / "SdrScan-Server.apk")
    copy(server_no_sdrplay_apk, server / "Android" / "SdrScan-Server-no-sdrplay.apk")
    write_text(server / "README.txt", SERVER_README)
    write_checksums(server)

    # ---- client
    client = DISTRIB / "Клієнт"
    copy(DIST / "windows" / "SDRScan-Client-Setup.exe", client / "Windows" / "SDRScan-Client-Setup.exe")
    linux_client_tar = client / "Linux" / "sdrscan-client-linux.tar.gz"
    if args.linux_client_tar:
        copy(Path(args.linux_client_tar), linux_client_tar)
    else:
        fresh_linux_client_tarball(linux_client_tar)
        print(f"  Клієнт/Linux/sdrscan-client-linux.tar.gz  ({linux_client_tar.stat().st_size / 1e6:.2f} MB)")
    linux_qt_client_tar = client / "Linux" / "sdrscan-client-linux-qt.tar.gz"
    if args.linux_qt_client_tar:
        copy(Path(args.linux_qt_client_tar), linux_qt_client_tar)
    else:
        fresh_linux_qt_client_tarball(linux_qt_client_tar)
        print(f"  Клієнт/Linux/sdrscan-client-linux-qt.tar.gz  ({linux_qt_client_tar.stat().st_size / 1e6:.2f} MB)")
    copy(client_apk, client / "Android" / "SdrScan-Client.apk")
    write_text(client / "README.txt", CLIENT_README)
    write_checksums(client)

    # ---- root checksums (docs + readmes; binaries already covered by subfolders)
    root_lines = []
    for item in sorted(p for p in DISTRIB.rglob("*") if p.is_file()):
        rel = item.relative_to(DISTRIB).as_posix()
        if item.name == "SHA256.txt":
            continue
        if rel.startswith("Сервер/") or rel.startswith("Клієнт/"):
            continue
        root_lines.append(f"{sha256(item)}  {rel}")
    (DISTRIB / "SHA256.txt").write_text("\n".join(root_lines) + "\n", encoding="utf-8", newline="\n")

    print("\n== result ==")
    for item in sorted(DISTRIB.rglob("*")):
        if item.is_file():
            rel = item.relative_to(DISTRIB).as_posix()
            print(f"{rel:58s} {item.stat().st_size / 1e6:7.2f} MB")


if __name__ == "__main__":
    try:
        sys.stdout.reconfigure(encoding="utf-8")
    except Exception:
        pass
    main()
