# SDR Scan

Система автоматичного сканування радіоефіру на RTL-SDR: **сервер** із донглом
шукає, демодулює й записує сигнали, а **нативні клієнти** для Windows, Linux і
Android слухають ефір, керують сервером і зберігають записи.

- Версія: `0.2.3` (файл [`VERSION`](VERSION))
- Релізи та готові інсталятори: [GitHub Releases](../../releases/latest)
- Документація: [`docs/help/src`](docs/help/src) (PDF/CHM збираються з неї)

## Скріншоти

### Клієнт (Windows)

| Сканер | Спектр і водоспад |
|---|---|
| ![Сканер](docs/screenshots/client-windows-scanner.png) | ![Спектр і водоспад](docs/screenshots/client-windows-spectrum.png) |

![Аналіз записів](docs/screenshots/client-windows-analysis.png)

### Сервер (Windows)

![Вікно сервера SDR Scan](docs/screenshots/server-windows-gui.png)

### Клієнт (Android)

| Сканер | Спектр і водоспад |
|---|---|
| [<img src="docs/screenshots/client-android-scanner.png" width="260" alt="Сканер (Android)">](docs/screenshots/client-android-scanner.png) | [<img src="docs/screenshots/client-android-spectrum.png" width="260" alt="Спектр і водоспад (Android)">](docs/screenshots/client-android-spectrum.png) |

| Профіль | Записи |
|---|---|
| [<img src="docs/screenshots/client-android-profile.png" width="260" alt="Профіль (Android)">](docs/screenshots/client-android-profile.png) | [<img src="docs/screenshots/client-android-recordings.png" width="260" alt="Записи (Android)">](docs/screenshots/client-android-recordings.png) |

### Сервер (Android)

[<img src="docs/screenshots/server-android.png" width="260" alt="Сервер SDR Scan (Android)">](docs/screenshots/server-android.png)

## Можливості

- Сканування профілю: окремі частоти й діапазони з кроком, режими `nfm`, `wfm`,
  `am`, `usb`, `lsb`, а також цифрові `p25`, `dmr`, `nxdn`, `nxdn96`, увімкнення/вимкнення точок.
- **Цифровий голос (P25 Phase 1/2, DMR, NXDN48/96)** через вбудований декодер DSD-FME
  (Windows/Linux, а в Android APK — нативно для arm64-v8a та x86_64): спектр, водоспад і
  сканер працюють разом із декодуванням. У ручному
  режимі (Live) працює **транкинг**: DSD-FME стежить за контрольним каналом і перемикає
  VFO на голосові канали (P25, DMR TIII/Cap+/Con+, NXDN), а клієнт показує TG/SRC/NAC.
- Розумний запис: поріг відносно шумової дорожки, pre-roll, `hang_ms`,
  `min_signal_ms`, стеля тривалості; **фільтр шуму** за спектральною пласкістю.
- Ручна частота, крокові кнопки ▲ / ▼ (і клавіші ↑ / ↓), Live-прослуховування, ручний запис.
- **Водоспад у дБ над шумом**: спектр/водоспад у шкалі −10…+30 дБ над шумом, усереднення кадрів (1…8), вирівнювання шумової доріжки («Рівний шум»), кнопка «Авто» (контраст/зсув), а жовта лінія порогу на спектрі = `squelch_db` профілю (тягнеться мишею і зберігається). FFT, смуга огляду, смуги за режимами й поріг зберігаються на сервері та синхронізуються між клієнтами.
- **Панорама спектра й водоспад** (Windows-клієнт): Огляд 240 кГц…3.2 МГц (типово
  2.4 МГц), FFT 256–2048, програмний VFO, перетягування панорами й смуги каналу,
  зум/контраст/зсув; **RF gain** 0…50 дБ із клієнта.
- **Аналіз записів**: осцилограма, спектрограма, відтворення з курсором,
  зум/контраст/зсув/гучність.
- Збереження налаштувань і останньої ручної частоти; автоперепідключення донгла.
- Записи WAV (16 кГц, моно, PCM16) + SQLite; сервер тримає буфер, клієнти
  синхронізують записи й за бажанням видаляють копію з сервера.
- Імпорт/експорт списків частот **ProScan** (CSV/HTML), імпорт додає без дублікатів.
- Багатокористувацький доступ: кілька клієнтів на один сервер (WebSocket + REST).
- Перевірка оновлень: кнопка «⟳ Оновлення» у застосунках (GitHub Releases).
- Без веб-інтерфейсу — лише нативні клієнти.

## Платформи

| Компонент | Платформа | Технології |
|---|---|---|
| Сервер (ядро) | Windows / Linux / Android | Python 3.11+, FastAPI, uvicorn, numpy, SQLite |
| Сервер · Windows | Windows 10/11 x64 | C# / WPF (.NET 8) + PyInstaller one-file |
| Сервер · Linux | Linux | Python + `rtl_tcp`, systemd-юніт |
| Сервер · Android | Android 8+ | Kotlin / Compose, Chaquopy, JNI → `librtlsdr`, OTG USB без root |
| Клієнт · Windows | Windows 10/11 x64 | C# / WPF (.NET 8), NAudio |
| Клієнт · Linux | Linux | Python, GTK4, GStreamer |
| Клієнт · Android | Android 8+ | Kotlin / Jetpack Compose, AudioTrack, foreground service |

## Структура репозиторію

```
server/
  core/app/            спільне Python-ядро сервера (REST /api/*, WebSocket /ws, сканер, демодулятори)
  tools/run_server.py  точка входу для PyInstaller
  windows/             sdrscan-server.spec, PowerShell-скрипти запуску
  windows-gui/         вікно сервера C# / WPF
  linux/               install.sh, run-rtl.sh, run-mock.sh, sdrscan.service
  android-app/         APK-сервер (Kotlin + Chaquopy + jniLibs)
  tests/               smoke-тести
client/
  windows/SdrScan.Wpf/ нативний клієнт Windows
  linux/sdrscan_gtk/   нативний клієнт Linux (GTK4)
  android/             нативний клієнт Android (Compose)
shared/                спільний C# код (ProScanList.cs, UpdateChecker.cs)
android-usb/           нативні джерела USB-стріму для Android (librtlsdr + libusb + Termux-патч)
android-dsd/           нативні джерела DSD-FME + mbelib для Android APK (arm64-v8a, x86_64)
installer/windows/     Inno Setup скрипти інсталяторів
vendor/windows-rtlsdr/ сторонні Windows-бінарники (rtl_tcp, librtlsdr, libusb, Zadig)
vendor/windows-dsd-fme/ декодер DSD-FME для цифрових режимів P25/DMR/NXDN (Windows x64)
tools/                 скрипти збірки (Windows, документація, дистрибутив, версія)
docs/                  ARCHITECTURE.md, PROTOCOL.md, help/src (джерела PDF/CHM)
.github/workflows/     CI: збірка інсталяторів, APK, документації, GitHub Release
```

## Швидкий старт (для розробки)

### Сервер без заліза (емулятор)

```powershell
cd server\windows
powershell -ExecutionPolicy Bypass -File .\install.ps1
powershell -ExecutionPolicy Bypass -File .\run-mock.ps1
```

Сервер слухає `0.0.0.0:47391`. У клієнті введіть IP і порт окремими полями.

### Сервер із реальним RTL-SDR

- **Windows:** драйвер WinUSB через Zadig (див. `docs/help/src/server-windows.html`),
  потім `run-rtl.ps1 -StartRtlTcp` або галочка «Запускати rtl_tcp автоматично» у
  вікні сервера.
- **Linux:** `sudo apt install rtl-sdr`, потім `rtl_tcp -a 127.0.0.1 -p 1234 &` і
  `./run-rtl.sh`.
- **Android:** APK `SdrScan-Server.apk`; донгл через OTG, вкладка «USB / RTL-SDR» →
  режим **B** → «Запустити USB» → вкладка «Сервер» → «Запустити».

## Збірка

Потрібні: .NET 8 SDK, Python 3.11+ (для Windows-збірки — 3.13), Node.js 22+,
Inno Setup 6 (Windows), JDK 17 + Android SDK (API 34) для APK.

```powershell
# Версія (оновлює VERSION, csproj, __init__.py, app.py, .iss)
python tools\set_version.py 0.2.3

# Windows: клієнт, сервер-GUI, PyInstaller-сервер, обидва інсталятори
powershell -ExecutionPolicy Bypass -File tools\build_windows.ps1

# Документація (PDF + CHM) — Edge + chmkit + PyMuPDF
npm ci --prefix tools\chmkit
python -m pip install pymupdf
python tools\build_docs.py

# Android (debug; release підписується ключем із env KEYSTORE_FILE/KEYSTORE_PASSWORD/
# KEY_ALIAS/KEY_PASSWORD)
cd client\android && .\gradlew.bat assembleDebug
cd server\android-app && .\gradlew.bat assembleDebug

# Дистрибутив "Дистрибутив/" з усіма платформами, PDF/CHM і SHA256.txt
python tools\make_distrib.py
```

Нативні бібліотеки для Android (`server/android-app/app/src/main/jniLibs/*.so`)
вже лежать у репозиторії; перезібрати їх можна `tools\build_usb.ps1` (потрібен NDK 27).

## CI та релізи

Workflow [`.github/workflows/build.yml`](.github/workflows/build.yml) запускається на
push у `main`, pull request, ручний запуск і на теги `v*`.

- **windows**: `dotnet publish` (self-contained single-file) → PyInstaller →
  Inno Setup → `SDRScan-Server-Setup.exe`, `SDRScan-Client-Setup.exe`; збірка PDF/CHM.
- **linux**: `apt install python3-venv rtl-sdr` → `server/linux/install.sh` (venv +
  залежності) → smoke-тест сервера в режимі `mock` (`/api/health`) → перевірка синтаксису
  GTK-клієнта → пакування `sdrscan-server-linux.tar.gz` і `sdrscan-client-linux.tar.gz`.
- **android**: `assembleRelease` для сервера й клієнта, підпис release-ключем із
  GitHub Secrets (`KEYSTORE_BASE64`, `KEYSTORE_PASSWORD`, `KEY_ALIAS`, `KEY_PASSWORD`).
- **bundle**: складає `Дистрибутив/`, рахує `SHA256.txt`, пакує zip і (для тегу `v*`)
  створює GitHub Release з усіма файлами.

Щоб випустити версію: `python tools/set_version.py X.Y.Z`, закомітити, поставити тег
`vX.Y.Z` і запушити тег — CI збере все й опублікує реліз. Застосунки перевіряють
оновлення через `releases/latest` і відкривають сторінку завантаження в браузері.

## Безпека

Автентифікації немає: сервер призначений для довіреної локальної мережі. Для доступу
через інтернет використовуйте VPN.
