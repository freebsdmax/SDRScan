SDR Scan Server
===============

Запуск: Пуск → SDR Scan Server (або sdrscan-server.exe).

Налаштування: %LOCALAPPDATA%\SdrScan\config.json
  backend        : auto | mock | rtltcp | sdrplay
  rtl_tcp_host   : 127.0.0.1
  rtl_tcp_port   : 1234
  port           : 47391

Справжній SDRplay RSP (native API):
  Інсталятор сервера містить офіційний SDRplay API 3.15 + драйвери RSP.
  Задача «SDRplay API 3.15 + RSP driver» позначена типово і встановлює
  службу SDRplayAPIService, sdrplay_api.dll (C:\Program Files\SDRplay\API\x64)
  та підписані драйвери RSP1/RSP1A/RSP1B/RSP2/RSPduo/RSPdx/RSPdxR2.
  Zadig для SDRplay НЕ потрібен.

  Як увімкнути:
  1. Підключіть RSP.
  2. Відкрийте SDR Scan Server → «Налаштування».
  3. Позначте «SDRplay RSP (native API)» (галочка «Режим емулятора» — знята).
  4. «Зберегти налаштування» → вкладка «Сервер» → «Запустити».
  У журналі: connected to SDRplay API 3.15: SDRplay RSP ...

  Параметри config.json:
    backend              : sdrplay
    sdrplay_serial       : ""          (порожньо — перший RSP)
    sdrplay_sample_rate  : 2400000     (2.0…3.2 MS/s)
    sdrplay_ppm          : 0.0
  Запуск без GUI: run-sdrplay.ps1. Шлях до DLL можна задати змінною
  SDRSCAN_SDRPLAY_API.

Справжній SDR (RTL-SDR):
  У комплекті вже є rtl_tcp.exe, librtlsdr.dll, libusb-1.0.dll і
  драйвер-утиліта Zadig.

  Драйвер (один раз):
  1. Вставте донгл RTL-SDR.
  2. Пуск → SDR Scan Server → Zadig
     (або галочка "Встановити драйвер" у кінці інсталяції).
  3. Options → List All Devices.
  4. Виберіть RTL2832/RTL2838 (Bulk-In, Interface 0).
  5. Driver: WinUSB → Replace Driver.

  Далі у вікні сервера зніміть галочку "Режим емулятора" і поставте
  "Запускати rtl_tcp автоматично", натисніть "Запустити".

Якщо rtl_tcp працює на іншому ПК:
  зніміть автозапуск, вкажіть хост/порт rtl_tcp.

Записи та база: %LOCALAPPDATA%\SdrScan\data
Порт за замовчуванням: 47391

Цифровий голос P25 / DMR / NXDN і транкинг:
  У теці dsd-fme поряд з sdrscan-server.exe лежить відкритий декодер
  DSD-FME (DSD-FME + mbelib). У клієнті виберіть режим p25, dmr, nxdn
  або nxdn96. Під час ручного прийому (кнопка Live) увімкнений транкинг:
  DSD-FME стежить за контролем каналу і сам переводить VFO на голосові
  канали (P25, DMR TIII/Cap+/Con+, NXDN). Для DMR/NXDN за потреби
  вкажіть у config.json:
    "dsd_trunking": true,
    "dsd_channel_map": "C:\\шлях\\channel_map.csv",
    "dsd_group_list": "C:\\шлях\\group.csv"
  Сканер також декодує цифрові частоти з профілю (без транкингу).
  В Android-сервері (APK) DSD-FME (mbelib) вбудований нативно для arm64-v8a
  і x86_64 — додатково нічого встановлювати не треба; цифрові режими
  p25/dmr/nxdn/nxdn96 і транкинг працюють одразу.
