# SDR Scan — повідомлення про сторонні компоненти

SDR Scan розповсюджується під **GNU General Public License v3.0 або пізнішої версії**
(`GPL-3.0-or-later`). Повний текст ліцензії проєкту — у файлі [`LICENSE`](LICENSE).

Copyright (C) 2026 freebsdmax (SDR Scan).

Цей файл перелічує основні сторонні компоненти, що входять до складу вихідного коду
та/або збірок SDR Scan. Він **не змінює** умов ліцензій цих компонентів: кожен із них
поширюється виключно за власною ліцензією, наведеною нижче або в каталогах `vendor/`
та `android-*/src/`. Повні тексти ліцензій треба зберігати в дистрибутиві разом із
відповідними компонентами.

## Компоненти, включені до збірок

### rtl-sdr (librtlsdr, rtl_tcp)

- Ліцензія: **GNU GPL v2.0 або пізнішої версії** (`GPL-2.0-or-later`).
- Джерела: <https://github.com/osmocom/rtl-sdr>.
- У репозиторії: `android-usb/src/rtl-sdr/` (вихідний код і `COPYING`).
- У збірках: `vendor/windows-rtlsdr/rtl_tcp.exe`, `librtlsdr.dll`; нативні бібліотеки
  Android-сервера (`librtlsdr`, `rtl_tcp`).

### libusb 1.0.27

- Ліцензія: **GNU LGPL v2.1 або пізнішої версії** (`LGPL-2.1-or-later`).
- Джерела: <https://github.com/libusb/libusb>.
- У репозиторії: `android-usb/src/libusb-1.0.27/` (вихідний код і `COPYING`).
- У збірках: `vendor/windows-rtlsdr/libusb-1.0.dll`; Android-бібліотеки
  (`libsdrusb.so`, `libfobosusb.so`, `libhackrfusb.so` та інші нативні модулі).

### libhackrf / HackRF

- Ліцензія: **BSD 3-Clause** (згідно з заголовками `hackrf.c`/`hackrf.h` та
  `vendor/windows-hackrf/README.txt`; файл `COPYING` у джерелах HackRF — GPL v2).
- Джерела: <https://github.com/greatscottgadgets/hackrf>.
- У репозиторії: `android-usb/src/hackrf/` (вихідні файли `hackrf.c`, `hackrf.h`).
- У збірках: `vendor/windows-hackrf/libhackrf.dll`; Android-бібліотека `libhackrfusb.so`.

### DSD-FME

- Ліцензія: переважно **ISC**; окремі файли (`dstar_header.c/h`, `descramble.h`,
  `fcs.h`) — **GPL v2.0**; див. `android-dsd/src/dsd-fme/COPYRIGHT`.
- Джерела: <https://github.com/lwvmobile/dsd-fme>.
- У репозиторії: `android-dsd/src/dsd-fme/`.
- У збірках: `vendor/windows-dsd-fme/dsd-fme.exe` (Windows) та
  `libsdr_dsd_fme.so` (Android).

### mbelib

- Ліцензія: **ISC** (дозвільна) з окремим патентним застереженням; див.
  `android-dsd/src/mbelib/COPYRIGHT`.
- Джерела: <https://github.com/szechyjs/mbelib>.
- У репозиторії: `android-dsd/src/mbelib/`.
- У збірках: входить до `dsd-fme.exe` / `libsdr_dsd_fme.so`.

### Cygwin runtime та MinGW-w64 runtime

- `vendor/windows-dsd-fme/` містить `cygwin1.dll` і бібліотеки runtime Cygwin, які
  постачаються за власними ліцензіями Cygwin (див. upstream Cygwin).
- `vendor/windows-rtlsdr/libwinpthread-1.dll` — за ліцензією MIT/BSD-style
  MinGW-w64 runtime.

### SDRplay API 3.15

- Ліцензія: **пропрієтарна ліцензія SDRplay Limited**; див.
  `android-usb/sdrplay/vendor/sdrplay_linux_api_arm64/LICENSE-sdrplay.txt` та
  документацію SDRplay API.
- Windows: `vendor/windows-sdrplay/SDRplay_RSP_API-Windows-3.15.exe` — офіційний
  незмінений інсталятор SDRplay, який запускається під час встановлення SDR Scan.
- Android: `android-usb/sdrplay/vendor/sdrplay_linux_api_arm64/` — офіційні
  бібліотеки Linux ARM64 API та супровідні файли.

### UHD 4.11 (Ettus/NI Research)

- Ліцензія: **GNU GPL v3.0 або пізніша** (`GPL-3.0-or-later`), див.
  `vendor/windows-uhd/LICENSE-UHD.txt`.
- Джерела: <https://github.com/EttusResearch/uhd>.
- Офіційний Windows-інсталятор:
  <https://files.ettus.com/binaries/uhd/latest_release/Windows-11-x64/VS2022/>.
- У збірках: `vendor/windows-uhd/uhd.dll`, `libusb-1.0.dll`,
  `uhd_find_devices.exe`, `uhd_usrp_probe.exe`, `uhd_config_info.exe`,
  `uhd_image_loader.exe`, образи `uhd-images/usrp_b200mini_fpga.bin` і
  `uhd-images/usrp_b200_fw.hex`, USB-драйвер `uhd-usbdriver/*` (INF + каталог
  Ettus Research), а також `sdrscan-uhd.dll` (in-process модуль, зібраний із
  `native/uhd-bridge`).
- `vendor/windows-uhd/LICENSE-LIBUSB.txt` — ліцензія libusb (LGPL-2.1-or-later).
- MSVC runtime DLL (`msvcp140.dll`, `vcruntime140.dll`, `vcruntime140_1.dll`)
  розповсюджуються app-local згідно з умовами Visual Studio Redistributable.

### Zadig

- Ліцензія: **GNU GPL v3.0**.
- Джерела: <https://zadig.akeo.ie/>.
- У збірках: `vendor/windows-rtlsdr/zadig.exe`.

## Залежності застосунків

- **Windows-клієнт:** NAudio 2.2.1 — MIT.
- **Python-сервер:** FastAPI, uvicorn, websockets, pydantic, numpy та їхні транзитивні
  залежності — під власними ліцензіями (переважно MIT, BSD, Apache-2.0); повні
  тексти містяться в метаданих відповідних пакетів.
- **Android-клієнт і сервер:** AndroidX, Jetpack Compose, Kotlin, Kotlin Coroutines,
  OkHttp та інші залежності Gradle — переважно Apache-2.0; повні тексти містяться
  в артефактах відповідних бібліотек.
- **Linux-клієнт і сервер:** PySide6 / Qt 6 (Qt Widgets, QtMultimedia, Qt Network) — за
  ліцензією **LGPL v3** (компоненти Qt під іншими відкритими ліцензіями, переважно
  BSD/Apache-2.0; тексти містяться в пакеті PySide6); запасний GTK-клієнт і GTK-вікно
  сервера — GTK4, PyGObject, GStreamer; NumPy та системні бібліотеки дистрибутива — під
  власними ліцензіями (LGPL, MIT, BSD тощо).

## Майбутні компоненти

### UVD-декодер на основі dump740

Якщо до SDR Scan буде включено код UVD-декодера, запозичений із проєкту **dump740**:

- Copyright (c) 2016 Alexandr Ivanov <alexandr.sky@gmail.com>.
- Ліцензія: **GNU GPL v3.0 або пізнішої версії** (`GPL-3.0-or-later`).
- Джерела: <https://github.com/SkyRzn/dump740>.

Станом на створення цього файлу код dump740 у репозиторії SDR Scan відсутній. У разі
інтеграції його повідомлення про авторські права та ліцензію треба зберегти у
відповідних файлах.
