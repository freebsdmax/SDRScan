# SDR Scan — памятка для следующей сессии (Linux / все платформы)

Обновлено: 2026-12-21. Версия проекта: `0.2.5a` — бета-релиз для проверки
(тег `v0.2.5a`, GitHub Release с пометкой «бета-реліз для перевірки»), ветка `main`.
Предыдущий коммит перед Android-мульти: `63fd1d5`; Android-мульти — `7a1bc6f`; версия
`0.2.5a` и правки сравнения версий/Android versionCode закоммичены следующим локальным
коммитом и отправлены с тегом.

Эта памятка нужна, чтобы в новой сессии на Linux не начинать с нуля: контекст прошлого
диалога не переносится, но исходники и этот файл — переносятся. Если пользователь указал
папку с исходниками, сначала прочитать `HANDOFF.md`, затем `git status`, `git log -5`.

> **Следующая сессия — Linux/Debian:** пользователь загрузит Debian и укажет папку
> с проектом, после чего нужно проверить работу **сервера и GTK4-клиента на Linux**.
> Подробный чек-лист и команды — в `LINUX_VERIFY.md` в корне проекта (копия лежит
> также в `Дистрибутив/LINUX_VERIFY.md`). Прочитать его сразу после этого файла.
> Локальные коммиты, которых нет на GitHub: `8bbc2a6`, `851a61d`, `d425c44`
> (`origin/main` = `671460b`); на Linux нужна копия проекта с ними.

## Что уже сделано (в этой рабочей копии)

### Windows-сервер и Windows-клиент
- Горячее подключение RTL-SDR/SDRplay, мульти-SDR склейка, выбор перекрытия
  `0/10/25/50 %`, меню «Огляд» (обычные частоты для одного приёмника, перекрытие для
  2+, один пункт для 3/5/… приёмников), автопереподключение каждые 5 с, очистка
  залипшей ошибки, исправление «рваного» звука при недоступном втором приёмнике,
  перезапуск службы SDRplayAPIService и installer recovery actions — уже были в
  коммитах до `85acff1` (`2a9f8c3`, `e1a13e2`, `5cb6569`, `85acff1`).
- В этой итерации код Windows-сервера/клиента не менялся; установщики в
  `dist\windows\` и `Дистрибутив\` от предыдущей сборки актуальны.

### Linux-клиент (`client/linux/sdrscan_gtk/`)
- `app.py`:
  - `Backend` теперь автоматически переподключается каждые 5 с после обрыва/ошибки
    (`RECONNECT_DELAY=5`, `CONNECT_TIMEOUT=5`, ping 10 с / timeout 5 с), generation-защита
    от старых сокетов; ручное «Відключитись» отключает автопереподключение.
  - `/ws` сообщения: `_closed`, `_error`, `_reconnecting`; при `_closed` сохраняется
    частичная запись; при нормальном `state`/`hello` очищается залипшая ошибка.
  - Меню «Огляд» — `Gtk.DropDown` вместо циклической кнопки. Для одного приёмника
    обычные частоты дискретизации, для 2+ — перекрытие 0/10/25/50 %, для 3/5/… — один
    пункт `6.48 МГц (мульти, 3 SDR)`, при 0 подключённых — «очікування SDR».
  - Выбор перекрытия отправляет `{"type":"multi_overlap","percent":...}`, выбор частоты —
    `sample_rate`; топология/ширина синхронизируются из `state` (`devices`,
    `connected_devices`, `multi_overlap_percent`, `span_choices`).
- `span_menu.py` — новый чистый модуль (без GTK) с `build_span_options(...)`;
  правила совпадают с Windows/Android-клиентами. Упакован в Linux tar.gz автоматически
  (`tools/make_distrib.py` включает все `.py` из `sdrscan_gtk`).

### Android-клиент (`client/android/`)
- `SdrClient.kt`: OkHttp WebSocket с `connectTimeout=5s`, `pingInterval=10s`,
  автопереподключение через 5 с (single-thread scheduler), generation-защита,
  ручной `disconnect()` отменяет реконнект, `shutdown()` для onDestroy.
- `SdrService.kt`: новые `onServerError` / `onReconnecting` / `onClosed`; очистка
  залипшего server error при нормальном `status` (`state != "error"`), статус
  «перепідключення…», новая action `ACTION_MULTI_OVERLAP` + `EXTRA_PERCENT`.
- `Models.kt`: `SpanChoice`, `SdrDeviceInfo`; в `Status` добавлены `multi`,
  `connectedDevices`, `multiOverlapPercent`, `spanChoices`, `devices`.
- `MainActivity.kt`: в `SpectrumTab` меню «Огляд» на `ExposedDropdownMenuBox`
  (по тем же правилам, что Linux/Windows), выбор rate → `ACTION_SAMPLE_RATE`, выбор
  overlap → `ACTION_MULTI_OVERLAP`; обновление ширины из state.
- Debug и release APK собраны; release подписан ключом из `.secrets/`
  (`KEYSTORE_FILE`, `KEYSTORE_PASSWORD`, `KEY_ALIAS=sdrscan`, `KEY_PASSWORD`; пароль
  лежит в `.secrets/keypass.txt` — не выводить в чат и не коммитить).
  Release: `client/android/app/build/outputs/apk/release/app-release.apk`.

### Android-сервер (`server/android-app/app/src/main/python/app/` и `java/com/sdrscan/server/`)
- Python-ядро синхронизировано с `server/core/app`: `config.py`, `scan.py`, `main.py`,
  `tuners/{__init__,base,rtltcp,multi,discovery,sdrplay}.py`.
  - В `main.py` сохранена Android-совместимая ветка импорта
    `WebSocketDisconnect as WebSocketDisconnected` для Starlette 0.27.
  - `models.py` намеренно оставлен Android-версией на pydantic v1 (`CompatModel`).
  - `server_launcher.py` принимает `rtl_endpoints`, выставляет
    `SDRSCAN_RTL_TCP_ENDPOINTS`, `SDRSCAN_RTL_TCP_ENDPOINTS_FILE` и патчит
    одноимённые поля `app.config` (Chaquopy переиспользует модуль между стартами).
  - `discovery.py`: `parse_rtl_endpoints`, `AndroidEndpointWatcher` — читает
    `filesDir/rtl_endpoints.txt` каждую секунду и добавляет/удаляет слоты
    `MultiDevice` (без перезапуска сервера). `create_devices("rtltcp")` при
    непустом `RTL_TCP_ENDPOINTS` всегда создаёт `MultiDevice` (даже с одним
    endpoint) и watcher. `MultiDevice.remove_device(dev_id)` добавлен в общее ядро.
- **Мульти-SDR на Android (RTL-SDR) реализован:**
  - `UsbSdr.kt` переписан на список `ActiveStream` / `UsbStreamInfo`: один
    `UsbDeviceConnection`, отдельный порт (`base`, `base+1`, …) и отдельный
    транспорт на каждый RTL-SDR. `endpointString()` отдаёт список
    `127.0.0.1:port` в `ServerBridge` → `server_launcher`.
  - Режим A (`rtl_tcp`): один дочерний `rtl_tcp` процесс на донгл (существующий
    `NativeUsb.rtlTcpStart`).
  - Режим B (JNI): для **одного** донгла — прежний in-process `NativeUsb.nativeStart`;
    для **2+** донглов автоматически используется процессный транспорт (как A),
    потому что `native_stream.c` — single-device singleton. Нативный C-код не менялся.
  - `BootReceiver`: attach/detach/unlock при активной USB-сессии запускают
    `UsbSdr.reconcile()` (остановить/поднять стріми под текущий состав донглов и
    перезаписать `rtl_endpoints.txt`); новый донгл без разрешения добавляется после
    тапа по нему в списке USB (`requestDevicePermission` сам вызывает reconcile).
  - UI Android-сервера переделано под 4 вкладки как в Windows-сервере: **Сервер**,
    **Сканування**, **Пристрої**, **Налаштування** (карточки, компактные кнопки без
    переносов, тёмная тема, опрос `/api/status|profile|health` для дашборда).
  - **Исправлен запуск с одним донглом (проверено живьём на OnePlus 8 Pro / Android 13):**
    - `MainActivity` больше не запускает сервер в демо-режиме при выбранном USB-режиме,
      если `UsbSdr.startStream` не удался: показывает причину и ждёт повторной попытки.
      `BootReceiver` при неудачном USB-старте тоже не поднимает mock, а ждёт донгл/дозвіл.
    - Старт USB/Python вынесен с main-потока на `Dispatchers.IO`; добавлены
      `UsbSdr.progress` и `ServerState.starting/lastError` для статуса «Запуск…».
    - Ожидание разрешения USB: таймаут 20 с вместо 30, немедленный abort при
      `USB_DEVICE_DETACHED`; после выдачи разрешения из списка устройств вызывается
      `reconcile`.
    - На холодном старте (Chaquopy уже в процессе после установки) от нажатия
      «Запустити» до `GET /api/health` — **1.43 с**; один RTL2838 в режиме B
      (`JNI`) на `127.0.0.1:1234`, `backend=multi`, `sample_rate=2400000`,
      `connected=true`; демо-режим не включается.
    - Отдельно отмечено: отключение донгла через ~10 с после подключения (в логе
      20:22:41 attach → 20:22:53 detach) похоже на нехватку питания OTG/пассивный хаб;
      нужен USB-хаб с внешним питанием 5 В / 2–2.5 А.
  - **SDRplay RSP на Android (arm64) — додано місток через офіційний Linux ARM64 API 3.15:**
    - `android-usb/sdrplay/`: `bridge.c` (glibc-хелпер: сам піднімає `sdrplay_apiService`,
      використовує справжній `libsdrplay_api`, віддає Python 16-бітний planar IQ через
      локальний TCP: hello 92 байти + кадри `SPQ1` + 8-байтові команди), `shim.c`
      (`shm_open`/`shm_unlink` → `SDRPLAY_SHM_DIR`, бо на Android немає `/dev/shm`).
    - `tools/build_sdrplay_android.py`: збирає `libsdrshim.so`, patched libusb
      (`TERMUX_USB_FD`, SONAME `libusb-1.0.so.0`) та хелпер; пакує офіційні файли API і
      glibc 2.35 (Ubuntu 22.04 arm64) у `jniLibs/arm64-v8a/lib*glibc*.so`; застосовує
      бінарні патчі до glibc/ld.so (див. `android-usb/sdrplay/vendor/glibc_arm64/README.md`):
      `set_robust_list` → nop, `faccessat2` → `faccessat`; `rseq` вимкнено через
      `GLIBC_TUNABLES=glibc.pthread.rseq=0` (Android app seccomp вбиває їх SIGSYS).
    - `SdrplayBridge.kt`: створює symlink-теку `filesDir/sdrplay_runtime` з точними
      SONAME на файли з `nativeLibraryDir`, запускає loader → хелпер; `jni_bridge.c`
      `sdrplayStart()` передає USB fd як 198 (`TERMUX_USB_FD=198`) і env.
    - `UsbSdr.kt`: розпізнає SDRplay (VID `0x1df7`), додає `sdrplay ...` у
      `rtl_endpoints.txt`; `SdrplayBridgeDevice` у Python (підклас `RtltcpDevice`, драйвер
      `sdrplay`, 2.0–3.2 MS/s, 0–50 дБ) приймає 16-бітний IQ; `AndroidEndpointWatcher`
      працює з типізованими endpoint'ами (`rtl ...` / `sdrplay ...`) і додає/прибирає
      RSP у панорамі. `device_filter.xml` + автодозвіл USB поширено на VID `0x1df7`.
    - На x86_64-емуляторі SDRplay недоступний (немає arm64-бібліотек). Офіційні файли
      SDRplay поширюються за EULA (`vendor/sdrplay_linux_api_arm64/LICENSE-sdrplay.txt`).
    - **Перевірено живцем на OnePlus 8 Pro / Android 13 з реальним SDRplay RSP1**
      (`1df7:2500`, серійник `0000000001`): API service завантажує прошивку, RSP1
      перераховується (`/dev/bus/usb/001/003` → `004`/`005`) і з новим fd сервер
      працює: `/api/health` показує `SDRplay RSP 0000000001`, `sample_rate=2400000`,
      `psd_age_ms` 3–50 мс, клієнт отримує потік. Автоповтор при перерахуванні:
      `UsbSdr.startSdrplayStream()` ловить зникнення deviceId, зупиняє старий helper,
      чекає новий RSP (дозвіл USB Android зберігає), відкриває новий fd і повторює
      запуск. Для RSP1 перший helper може впасти на `sdrplay_api_Init` через reset —
      це теж ловиться і повторюється.
    - Особливості libusb для glibc-збірки (`tools/build_sdrplay_android.py`):
      `-D__ANDROID__=1` + stub `android/log.h`, щоб `linux_usbfs` не намагався створити
      netlink-сокет (SELinux `EACCES`) і вважав `/dev/bus/usb` наявним; `accept4()`
      замість `accept()` (glibc `accept` = syscall 202, який app seccomp вбиває SIGSYS);
      `find_usbfs_path` fallback для glibc-збірки.
    - Debug-only `com.sdrscan.server.action.SDRPLAY_PROBE` / `SdrplayBridge.probe()`
      лишається для перевірки рантайму без RSP (release-збірка ігнорує).
- Release APK собран и подписан тем же ключом и установлен на тестовый телефон
  (`192.168.50.202:37549`): `server/android-app/app/build/outputs/apk/release/app-release.apk`.
  Версия осталась `0.2.5a` (versionCode 20501); если нужен новый публичный релиз —
  поднять до `0.2.5b` и перевыпустить тег/ассеты.

### Документация
- Обновлены `docs/releases/v0.2.5.md`, `docs/wiki/Clients.md`,
  `docs/wiki/Spectrum-and-IQ.md`, `docs/wiki/Server.md`, `docs/wiki/Quick-Start.md`,
  `docs/help/src/client-linux.html`, `docs/help/src/client-android.html`,
  `docs/help/src/server-android.html`, `README.md` (описание всех клиентов, меню,
  мульти-RTL на Android-сервере и **SDRplay RSP на Android (arm64) через glibc-місток**;
  также исправлены устаревшие абзацы про «две вкладки» и «авто-демо при блокировке»).
- После правок SDRplay нужно пересобрать `python tools/build_docs.py` и
  `python tools/make_distrib.py --skip-docs` (как обычно).

## Проверки, которые уже прошли
- `py_compile` Linux-клиента и Android-сервера — OK.
- `test_linux_backend.py` (временный, вне репозитория): авто-реконнект после закрытия
  сервером, повторный hello, ручной disconnect без возобновления — OK.
- `span_menu.build_span_options`: 2 приёмника (4 варианта, выбран 25 %), 1 приёмник
  (240 кГц…2.4 МГц), 3 приёмника (один пункт), SDRplay (2.0/2.4/3.2 МГц), ожидание — OK.
- Android: `client\android\gradlew.bat assembleDebug` — BUILD SUCCESSFUL;
  `assembleRelease` (client и server, подписанные) — BUILD SUCCESSFUL.
- Android-сервер (мульти-RTL): временный `test_android_endpoints.py` проверяет
  `AndroidEndpointWatcher` + `MultiDevice.remove_device`/`add_device` на 2→1→3→0→1
  приёмниках (ширина 3.78→2.4→6.48→ожидание→2.4 МГц); `test_android_create_devices.py`
  проверяет ветку `create_devices("rtltcp")` с `RTL_TCP_ENDPOINTS`/файлом. Оба — OK.
- Android-сервер на OnePlus 8 Pro (Android 13, `192.168.50.202:37549`): холодный старт
  с одним RTL2838 (режим B/JNI) — `/api/health` через 1.43 с, демо не включается;
  фиксированный `0.2.5a` APK установлен.
- SDRplay Android bridge (RSP1 `1df7:2500`, Android 13):
  - `SdrplayBridgeDevice` + `MultiDevice` + `AndroidEndpointWatcher` проверены на
    временном fake-helper (TCP hello, `SPQ1` кадры, команды, typed endpoints) — OK.
  - На телефоне debug-сборка (re-sign release key): symlink-рантайм, loader → helper →
    `sdrplay_apiService`, `sdrplay_api_Open`, `ApiVersion 3.15`, `GetDevices=0` без RSP;
    лог `files/sdrplay_probe.log`. Debug-only broadcast
    `com.sdrscan.server.action.SDRPLAY_PROBE` (игнорируется release-сборкой) запускает
    `SdrplayBridge.probe`; используйте его для проверки рантайма без железа.
  - Первый запуск под app seccomp падал SIGSYS на `set_robust_list`/`faccessat2`; патчи
    glibc 2.35 + `GLIBC_TUNABLES` решили (подробности в `vendor/glibc_arm64/README.md`).
  - Поздний SIGSYS на `accept` (syscall 202) исправлен переходом на `accept4()`
    (bionic-совместимый syscall 242).
  - libusb для glibc сначала не видел usbfs (SELinux `EACCES` на `/dev/bus/usb`) и
    падал на netlink hotplug; исправлено сборкой с `-D__ANDROID__=1` + stub
    `android/log.h` и безусловным `/dev/bus/usb` в `find_usbfs_path`.
  - **Живой SDRplay RSP1 (`1df7:2500`) проверен**: первый helper загружает прошивку,
    RSP перераховується; `UsbSdr` автоматично ловить це, перезапускає helper на новому
    fd и поднимает сервер; `/api/health` та `/api/status` показывают живой SDRplay-поток
    (`psd_age_ms` 3–50 мс, `clients=1`). Полный цикл отключения/повторного подключения
    RSP ещё стоит проверить вручную (см. ниже).
- Linux-клиент GUI и Linux-сервер на Linux живьём не запускались (эта машина Windows).

## Что сделать в следующей Linux-сессии
1. Прочитать `HANDOFF.md`, `LINUX_VERIFY.md`, проверить `git status` и `git log -5` в указанной папке.
   В Linux-сессии пользователь попросит проверить работу сервера и Linux-клиента —
   пройти чек-лист `LINUX_VERIFY.md` (сервер в изолированной temp-папке, mock и реальные
   RTL-SDR/SDRplay при наличии, затем GTK4-клиент: запуск, подключение, спектр/водопад,
   звук, меню «Огляд», авто-реконнект) и записать результаты сюда.
2. Если нужно пересобрать дистрибутив на Linux:
   ```bash
   python3 tools/build_docs.py   # нужен системный Python с PyMuPDF/Node/Edge/CHM-инструментами
   python3 tools/make_distrib.py --skip-docs
   ```
   Linux тарболы (`server/core/app` + `server/linux` и `client/linux/sdrscan_gtk`)
   упаковываются из исходников; Android APK берутся из `app/build/outputs/apk/release/`.
3. Проверить Linux-сервер в изолированной временной папке (не трогать рабочие данные):
   `SDRSCAN_CONFIG`, `SDRSCAN_DATA`, `SDRSCAN_STATE`, `SDRSCAN_HOME`, `SDRSCAN_PORT`
   на свободный порт. Проверить `/api/health`, `/api/status`, `/ws`, `multi_overlap`,
   `sample_rate`, переключение 1↔2 приёмника; при наличии железа — RTL-SDR и SDRplay.
4. Проверить Linux-клиент под GTK4/GStreamer (`./run.sh` или с `xvfb-run`):
   подключение, обрыв сервера → «перепідключення…» и авто-возврат, ручной
   «Відключитись», меню «Огляд» (1 приёмник / 2 / 3 / 0), выбор 0/10/25/50 %.
   Убедиться, что PyGObject `Gtk.StringList.new(labels)` и `Gtk.DropDown.set_model`
   работают в целевой версии GTK4.
5. Проверить Android-сервер на реальном устройстве/эмуляторе:
   - один RTL-SDR, режим B — прежний JNI-стрім;
   - два RTL-SDR через OTG-хаб, режим B → два `rtl_tcp` процесса на 1234/1235,
     в клиенте мульти-панорама 3.78 МГц (25 %);
   - attach/detach при работающем сервере — панорама 2.4↔3.78/6.48 МГц без
     перезапуска сервера; донгл без разрешения после тапа появляется в панораме;
   - проверить лог `rtl_endpoints.txt` и `USB журнал`;
   - **SDRplay RSP (arm64)**: подключить RSP к OTG, разрешить USB, «Запустити USB» →
     в журнале `SDRplay bridge: …`, `selected SDRplay RSP serial=…`, `listening on
     127.0.0.1:<port>`, в Python `connected to SDRplay bridge`; проверить звук/спектр,
     перестройку частоты, gain, 2.0/2.4/3.2 MS/s, совместную панораму с RTL-SDR,
     отсоединение/повторное подключение. На реальном RSP ещё не проверялось.
     Для повторной проверки рантайма без железа — debug-зборка + broadcast
     `com.sdrscan.server.action.SDRPLAY_PROBE` (см. HANDOFF выше).
6. Не перезаписывать установленные `C:\Program Files\...` без явной просьбы; для
   Windows-сборок использовать `server\windows\.venv\Scripts\python.exe` и
   `tools\build_windows.ps1`; для документации — системный Python (PyMuPDF).
7. Новые изменения коммитить локально в `main`; push/релиз — только по запросу.

## Важные детали реализации (чтобы не сломать)
- `auto` всегда создаёт `MultiDevice`, даже с одним приёмником (нужно для hot-add).
- Для одного подключённого приёмника `MultiDevice` показывает его полную ширину;
  для чётного числа 2+ перекрытие внутренних срезов задаёт `multi_overlap_percent`
  (0–50 %, по умолчанию 25 %; 2×2.4 МГц: 0 %→4.32, 10 %→4.10, 25 %→3.78, 50 %→3.24).
  Для нечётного числа (3, 5, …) центральный приёмник стоит в центре, перекрытие не
  меняет сумму — клиенты показывают один пункт.
- `state.multi` — это «>1 устройство в списке», а не «режим MultiDevice»; клиенты
  определяют меню по `state.devices` (числу `connected`) и `span_choices`, а не по
  одному `multi`.
- SDRplay: `_api_acquire`/`_api_release` считают ссылки и не закрывают API под активным
  RSP; `RtlProcessManager` перезапускает зависший `rtl_tcp`; неудачные ретраи уже
  отключённого слота не должны вызывать `_on_topology_change` (иначе рвётся звук).
- SDRplay на Android: `SdrplayBridgeDevice` — отдельный класс для bridge-endpoint'ов;
  `AndroidEndpointWatcher` работает только с typed-форматом (`rtl host:port` /
  `sdrplay host:port`), plain `host:port` считается RTL. `SdrplayBridgeDevice` наследует
  DSP от `RtltcpDevice`, но читает 16-битные planar-кадры; не путать с Windows/Linux
  `SdrplayDevice` (там ctypes API). При правке протокола менять синхронно
  `android-usb/sdrplay/protocol.h`, `bridge.c` и `sdrplay_bridge.py`.
- SDRplay Android glibc: `libc_glibc.so` и `libld_glibc.so` в `jniLibs` — **патченные**
  копии (строятся `tools/build_sdrplay_android.py` из `vendor/glibc_arm64/`), не
  запускать glibc-хелпер без `GLIBC_TUNABLES=glibc.pthread.rseq=0` и `LD_PRELOAD=libsdrshim.so`.
  Требуется sysroot Ubuntu 22.04 arm64 в `SDRPLAY_GLIBC_SYSROOT` (по умолчанию
  `C:\Users\Max\AppData\Local\Temp\opencode\sdrplay_glibc\root`; при отсутствии —
  распаковать Ubuntu base 22.04.5 arm64 + dev пакеты).
- SDRplay Android runtime: `filesDir/sdrplay_runtime` содержит symlink'и с точными
  SONAME на `nativeLibraryDir/lib*.so`; helper/loader/API service запускаются только
  оттуда (APK legacy packaging). `UsbSdr` передаёт USB fd как 198. После изменения
  `jni_bridge.c` пересобрать `tools\build_usb.ps1`, после `bridge.c`/`shim.c`/vendor —
  `tools\build_sdrplay_android.py`, затем Gradle.
- Windows SDRplay служба: установщик `installer/windows/server.iss` настраивает
  `sc failure SDRplayAPIService ...` и запускает службу; на этой машине служба была
  вручную запущена и работает.
- Секреты Android-подписи лежат в `.secrets/`; не печатать `keypass.txt` в ответах и не
  коммитить изменения `.secrets` (проверить `.gitignore`).

## Полезные пути
- Ядро сервера: `server/core/app/` (`tuners/multi.py`, `discovery.py`, `sdrplay.py`,
  `scan.py`, `main.py`, `config.py`).
- Windows GUI: `server/windows-gui/`; Windows-клиент: `client/windows/SdrScan.Wpf/`.
- Linux-клиент: `client/linux/sdrscan_gtk/` (`app.py`, новый `span_menu.py`).
- Android-клиент: `client/android/app/src/main/java/com/sdrscan/client/`.
- Android-сервер: `server/android-app/app/src/main/python/app/` и
  `server/android-app/app/src/main/java/com/sdrscan/server/`.
- SDRplay Android bridge: `android-usb/sdrplay/{bridge.c,shim.c,protocol.h,vendor/}`,
  `tools/build_sdrplay_android.py`, `server/android-app/app/src/main/java/com/sdrscan/server/SdrplayBridge.kt`,
  `server/android-app/app/src/main/python/app/tuners/sdrplay_bridge.py`.
- Дистрибутив: `Дистрибутив/`; сборка Windows: `dist/windows/`.
- Документация: `docs/wiki/`, `docs/help/src/`, `docs/releases/v0.2.5.md`.
