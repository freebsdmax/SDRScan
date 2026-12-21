# SDR Scan — проверка сервера и клиента на Linux (Debian)

> Этот файл — задание для следующей сессии, когда пользователь запустит OpenCode
> на Debian и укажет папку с проектом. Сначала прочитать `HANDOFF.md`, затем этот
> файл, затем `git status` и `git log -5 --oneline`.

## Цель

Проверить на реальном Linux (Debian 12+), что:

1. Python-сервер SDR Scan запускается и работает (`server/core/app` через
   `server/linux/run*.sh`), в изолированной временной папке, не трогая рабочие
   данные.
2. Нативный Linux-клиент GTK4 (`client/linux/sdrscan_gtk`) запускается,
   подключается к серверу, показывает спектр/водопад, звук (если есть звуковое
   устройство), меню «Огляд» и переподключение.
3. При наличии подключённых SDR (RTL-SDR / SDRplay, проброшенных в Debian)
   проверить реальный приём и, по возможности, совместную панораму.

## 0. Сначала проверить состав проекта

- Проект мог быть скопирован с Windows-машины (`D:\sdrscan`) или клонирован с
  GitHub. Локальные коммиты, которых ещё нет на GitHub:
  - `8bbc2a6` — Android-сервер: без авто-демо, быстрый старт, 4 вкладки;
  - `851a61d` — Android SDRplay RSP bridge (arm64);
  - `d425c44` — SDRplay RSP1: firmware reset/перерахування, libusb, accept4.
  На GitHub `origin/main` сейчас `671460b`; релиз `v0.2.5a` не содержит этих
  исправлений. Если в Linux-папке `git log` заканчивается на `671460b` — это
  старая версия; сказать пользователю, что нужна локальная копия с коммитами
  `d425c44` (или попросить разрешение на push с Windows-машины).
- Проверить `VERSION` (должно быть `0.2.5a`) и `git status`.
- Не использовать старые `build/`, `.venv/`, `C:\...` пути и Windows-бинарники.
  Linux-сервер и клиент должны собирать/устанавливать окружение заново.
- Секреты `.secrets/` не нужны для Linux-проверки сервера/клиента; не выводить
  их содержимое в чат.

## 1. Требования Debian

Базово:

```bash
sudo apt update
sudo apt install -y git python3 python3-venv python3-pip \
  python3-gi gir1.2-gtk-4.0 gir1.2-gst-plugins-base-1.0 \
  gstreamer1.0-plugins-good gstreamer1.0-plugins-bad libgstreamer1.0-0 \
  rtl-sdr
```

Для реального RTL-SDR может понадобиться пакет `librtlsdr0`/udev-правила
`rtl-sdr` и членство пользователя в группе `plugdev` (перелогиниться после
`usermod -aG plugdev "$USER"`).

SDRplay на Linux использует **не** Android-мост, а официальный SDRplay API
Linux 3.x (`libsdrplay_api.so`, служба `sdrplay_apiService`). Если RSP нужен
для проверки — установить официальный Linux API 3.15 с сайта SDRplay; без него
проверять только RTL-SDR/`mock`.

Проверить доступность оборудования:

```bash
lsusb | grep -Ei '0bda|1df7'     # RTL-SDR (0bda:2838) / SDRplay (1df7:...)
which rtl_tcp rtl_test
```

## 2. Сервер в изолированной папке

Сначала установить Python-зависимости сервера (создаёт `server/linux/.venv`):

```bash
cd <project>/server/linux
chmod +x *.sh
./install.sh
```

Затем тест **mock** (явный демо-режим, без железа), с отдельными временными
`HOME/CONFIG/DATA/STATE` и своим портом (например, 48391), чтобы не трогать
рабочие данные:

```bash
TMP="$(mktemp -d /tmp/sdrscan-linux.XXXXXX)"
cd <project>/server/linux
SDRSCAN_HOME="$TMP/home" \
SDRSCAN_CONFIG="$TMP/config.json" \
SDRSCAN_DATA="$TMP/data" \
SDRSCAN_STATE="$TMP/state.json" \
SDRSCAN_HOST=127.0.0.1 \
SDRSCAN_PORT=48391 \
SDRSCAN_BACKEND=mock \
./run-mock.sh >"$TMP/server.log" 2>&1 &
echo $! >"$TMP/server.pid"
```

Подождать 3–5 с и проверить:

```bash
curl -s http://127.0.0.1:48391/api/health
curl -s http://127.0.0.1:48391/api/status
curl -s http://127.0.0.1:48391/api/sdrs
cat "$TMP/server.log"
```

Ожидается: `ok: true`, `backend: "mock"`, `connected: true`, есть спектр/PSD.
Проверить `/ws` (можно временным Python-скриптом с пакетом `websockets` из
`server/linux/.venv`): приходит `hello`, затем `spectrum` (JSON с base64
`data`, 1024 байта), `audio` + бинарные аудио-кадры. Сервер должен работать без
единого клиента (shadow-режим).

### Реальный RTL-SDR / SDRplay

Если оборудование проброшено в Debian (VMware/VirtualBox USB passthrough или
физический ПК):

- RTL-SDR: запустить `./run.sh` (backend `auto`, по умолчанию) с теми же
  временными переменными и портом 48391. Сервер сам запустит `rtl_tcp` для
  каждого донгла и найдёт SDRplay через API. Проверить `/api/health`,
  `/api/sdrs`, `/api/status`, звук/спектр через `/ws`. Без железа `auto`
  использует demo только если реальных SDR нет; при найденном, но недоступном
  устройстве должен показывать ожидание, а не молча демо.
- SDRplay: установить официальный Linux API 3.15 (x86_64/arm64), убедиться, что
  `sdrplay_apiService` запущен и `ldconfig` видит `libsdrplay_api.so.3`;
  проверить `./run-sdrplay.sh` и `auto`-режим с RSP.
- Два и более приёмников: проверить мульти-панораму (`state.devices`,
  `span_choices`, `multi_overlap_percent`, переключение 0/10/25/50 %),
  подключение/отключение на ходу (если есть USB-хаб).
- Остановить сервер после теста: `kill "$(cat "$TMP/server.pid")"`.

## 3. Linux-клиент GTK4

```bash
cd <project>/client/linux/sdrscan_gtk
chmod +x install.sh run.sh
./install.sh       # apt: PyGObject/GTK4/GStreamer, venv с --system-site-packages, websockets
./run.sh
```

Запускать нужно в графической сессии Debian (X11/Wayland). Если сессия
headless — использовать `xvfb-run -a ./run.sh`, но проверить хотя бы запуск
окна и логи; для звука нужен реальный GStreamer audio sink (в VM без звука
проверить наличие/выбор sink, не считать отсутствие звука ошибкой клиента).

В окне клиента:

- ввести хост `127.0.0.1` и порт `48391`, нажать «Підключитись»;
- убедиться, что статус `online`, идут спектр и водопад, обновляется частота;
- проверить вкладки/меню: «Сканер», «Спектр», «Аналіз записів»; меню «Огляд»
  (для 1 приёмника — частоты, для 2+ — 0/10/25/50 % перекрытия);
- если есть звук — проверить воспроизведение (WFM/NFM), паузу/записи;
- обрыв сервера (остановить сервер) → клиент должен показать
  «перепідключення…» и сам восстановиться после запуска сервера; ручной
  «Відключитись» не должен запускать авто-реконнект;
- просмотреть вывод в терминале на ошибки GTK4/PyGObject/GStreamer.
  Особое внимание: `Gtk.StringList.new(labels)` и `Gtk.DropDown.set_model`
  в `app.py` (на Windows не проверялись).

Остановить клиент после проверки.

## 4. Что зафиксировать в HANDOFF.md после проверки

- Версию/коммит, на котором проверялось, и версии Debian/Python/GTK.
- Команды, которые реально сработали (или ошибки установки пакетов).
- Результаты: сервер mock / реальный RTL / SDRplay, `/api/health` фрагмент,
  клиент GTK (запуск, окно, онлайн, спектр, звук, реконнект).
- Найденные баги и исправления; обновить `HANDOFF.md` и закоммитить локально.
- Если правится `server/linux/README.md`: там есть устаревшие строки
  («Data lives in D:\sdrscan\data», старый текст про fallback mock) — привести
  в соответствие с фактическим поведением.

## Ограничения

- Не перезаписывать установленные приложения/службы без явной просьбы.
- Использовать только изолированные временные каталоги для тестов
  (`SDRSCAN_HOME`, `SDRSCAN_CONFIG`, `SDRSCAN_DATA`, `SDRSCAN_STATE`,
  `SDRSCAN_PORT`).
- Android-мост SDRplay (`android-usb/sdrplay`, glibc 2.35 arm64) на Linux-ПК не
  нужен и не используется; на Debian SDRplay работает через официальный
  Linux API.
