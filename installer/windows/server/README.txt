SDR Scan Server
===============

Запуск: Пуск → SDR Scan Server (або sdrscan-server.exe).

Налаштування: %LOCALAPPDATA%\SdrScan\config.json
  backend        : auto | mock | rtltcp | sdrplay   (типово auto)
  auto_rtl_tcp   : true        (у auto запускати rtl_tcp для кожного RTL-SDR)
  rtl_tcp_host   : 127.0.0.1   (лише явний rtltcp)
  rtl_tcp_port   : 1234        (у auto — базовий порт)
  rtl_tcp_exe    : ""          (порожньо — автопошук rtl_tcp.exe)
  port           : 47391

Автоматичний режим auto (типово, усі SDR):
  Якщо у вікні сервера знято обидві галочки — «Режим емулятора (mock)» і
  «Лише SDRplay RSP (native API)» — сервер сам знаходить усі підключені
  RTL-SDR і SDRplay RSP.
  - Для кожного RTL-SDR запускається власний rtl_tcp.exe -d <індекс> на
    вільному локальному порту (базовий + індекс) і автоматично
    перезапускається, якщо процес завершився.
  - Усі SDRplay RSP відкриваються через native API.
  - Один приймач працює як звичайний SDR; два й більше об'єднуються в одну
    широку панораму (ділянки 90 % смуги RTL-SDR / 92 % SDRplay
    перекриваються й вирівнюються за рівнем). VFO, Live-звук, сканер і
    записи веде приймач, що покриває поточну частоту; решта наповнює
    спектр і водоспад. Приклади: 3×RTL-SDR 2.4 MS/s ≈ 6.48 МГц;
    RTL-SDR 2.4 + SDRplay 2.4 MS/s ≈ 3.8 МГц.
  - У журналі: auto: detected N RTL-SDR dongle(s), auto: rtl_tcp for RTL-SDR
    #..., connected to SDRplay API ..., multi-SDR ready: ... span ...
  - GET /api/sdrs показує кожен приймач, його роль (active/panorama), смугу
    та стан. Набір пристроїв визначається при запуску сервера; вже наявні
    приймачі після перепідключення відновлюються автоматично.
  Якщо SDR не знайдено — сервер переходить на емулятор (mock).

Справжній SDRplay RSP (native API):
  Інсталятор сервера містить офіційний SDRplay API 3.15 + драйвери RSP.
  Задача «SDRplay API 3.15 + RSP driver» позначена типово і встановлює
  службу SDRplayAPIService, sdrplay_api.dll (C:\Program Files\SDRplay\API\x64)
  та підписані драйвери RSP1/RSP1A/RSP1B/RSP2/RSPduo/RSPdx/RSPdxR2.
  Zadig для SDRplay НЕ потрібен.

  Як увімкнути (лише SDRplay, без RTL-SDR):
  1. Підключіть RSP.
  2. Відкрийте SDR Scan Server → «Налаштування».
  3. Позначте «Лише SDRplay RSP (native API)» (галочка «Режим емулятора» — знята).
     Щоб використовувати RSP разом з RTL-SDR, натомість зніміть обидві галочки
     (режим auto).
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

  Далі у вікні сервера зніміть галочки «Режим емулятора (mock)» і
  «Лише SDRplay RSP (native API)» — працює режим auto: сервер сам запускає
  rtl_tcp для кожного підключеного RTL-SDR (галочка «Автоматично запускати
  rtl_tcp для кожного RTL-SDR» увімкнена), а кілька донглів зшиваються в
  ширшу панораму. Натисніть «Зберегти налаштування» → «Запустити».

Явно один зовнішній rtl_tcp (не обов'язково):
  У config.json задайте "backend": "rtltcp", "rtl_tcp_host" і "rtl_tcp_port"
  (або SDRSCAN_BACKEND=rtltcp, SDRSCAN_RTL_TCP_HOST, SDRSCAN_RTL_TCP_PORT)
  і запустіть rtl_tcp на вказаному хості/порту. У режимі auto хост
  ігнорується (сервер завжди запускає локальні rtl_tcp на 127.0.0.1).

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
