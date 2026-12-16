SDR Scan Server
===============

Запуск: Пуск → SDR Scan Server (або sdrscan-server.exe).

Налаштування: %LOCALAPPDATA%\SdrScan\config.json
  backend        : auto | mock | rtltcp
  rtl_tcp_host   : 127.0.0.1
  rtl_tcp_port   : 1234
  port           : 47391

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
