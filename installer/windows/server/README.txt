SDR Scan Server
===============

Запуск: Пуск → SDR Scan Server (або sdrscan-server.exe).
Ядро сервера: Rust (sdrscan-server-rust.exe, типово) або Python (sdrscan-server.exe;
галочка «Ядро сервера: Rust» у вікні сервера або ярлик «SDR Scan Server (Rust, console)»).

Налаштування: %LOCALAPPDATA%\SdrScan\config.json
  backend        : auto | mock | rtltcp | sdrplay | fobos | hackrf   (типово auto)
  auto_rtl_tcp   : true        (у auto запускати rtl_tcp для кожного RTL-SDR)
  rtl_tcp_host   : 127.0.0.1   (лише явний rtltcp)
  rtl_tcp_port   : 1234        (у auto — базовий порт)
  rtl_tcp_exe    : ""          (порожньо — автопошук rtl_tcp.exe)
  port           : 47391

Автоматичний режим (завжди увімкнений, усі SDR):
  Автоматичне виявлення SDR працює завжди; окремих галочок SDRplay чи
  автозапуску rtl_tcp немає. У «Налаштуваннях» є лише галочка
  «Демо-режим (емулятор)» — вона типово знята.
  - Сервер сам знаходить усі підключені RTL-SDR, SDRplay RSP, RigExpert Fobos SDR і HackRF One.
  - Для кожного RTL-SDR запускається власний rtl_tcp.exe -d <індекс> на
    вільному локальному порту (базовий + індекс) і автоматично
    перезапускається, якщо процес завершився.
  - Усі SDRplay RSP відкриваються через native API; якщо RSP зайнятий іншою
    програмою, він визначається через USB PnP і показується як «очікування»
    (сервер повторює підключення), а не замінюється демо-режимом.
  - Fobos SDR (rev 2.x/3.x з agile-прошивкою і rev 4.x) відкривається напряму
    через libusb-1.0 без rtl_tcp; якщо прошивка стокова або пристрій зайнятий,
    він так само показується як «очікування».
  - HackRF One (USB 1d50:6089, 2–20 MS/s) відкривається напряму через
    libhackrf.dll (у комплекті) без rtl_tcp; потрібен драйвер WinUSB (Zadig).
  - Один приймач працює як звичайний SDR; два й більше об'єднуються в одну
    широку панораму (ділянки 90 % смуги RTL-SDR / 92 % SDRplay
    перекриваються й вирівнюються за рівнем). VFO, Live-звук, сканер і
    записи веде приймач, що покриває поточну частоту; решта наповнює
    спектр і водоспад. Приклади: 3×RTL-SDR 2.4 MS/s ≈ 6.48 МГц;
    RTL-SDR 2.4 + SDRplay 2.4 MS/s ≈ 3.8 МГц.
  - Вкладка «Пристрої» показує всі виявлені SDR, драйвер, стан (працює /
    очікування / помилка), що кожен робить зараз, центр і смугу.
  - У журналі: auto: detected N RTL-SDR dongle(s), auto: rtl_tcp for RTL-SDR
    #..., connected to SDRplay API ..., multi-SDR ready: ... span ...
  - Демо-режим (mock) використовується ЛИШЕ якщо увімкнено галочку
    «Демо-режим (емулятор)» або якщо реальних SDR зовсім не знайдено.
  - GET /api/sdrs показує кожен приймач, його роль (active/panorama), смугу
    та стан. Набір пристроїв визначається при запуску сервера; вже наявні
    приймачі після перепідключення чи звільнення відновлюються автоматично.
    Ширина панорами динамічна: коли донгл витягнути — він виключається зі
    зшивання і ширина зменшується (один приймач = його повна смуга, напр.
    2.4 МГц); після повторного підключення сервер перезапускає rtl_tcp (якщо
    завис) / перевідкриває RSP і знову розширює панораму без перезапуску
    сервера. Якщо сервер стартував з одним донглом, а потім підключили другий
    RTL-SDR або SDRplay RSP, фоновий спостерігач (кожні 2 с) сам додає його в
    панораму без перезапуску сервера; перезапуск потрібен лише якщо при старті
    реальних SDR не було зовсім.
    Клієнт Windows при втраті зв'язку перепідключається кожні 5 с і очищає
    застарілу помилку в нижній строці після відновлення стану.
    Перекриття для двох приймачів: "multi_overlap_percent": 25.0 (0–50 %,
    поле «Перекриття панорами, %»); менше — ширша панорама (0 % → 2×RTL 2.4
    дають 4.32 МГц), але VFO в центрі ближче до краю смуги.

Справжній SDRplay RSP (native API):
  Інсталятор сервера містить офіційний SDRplay API 3.15 + драйвери RSP.
  Задача «SDRplay API 3.15 + RSP driver» позначена типово і встановлює
  службу SDRplayAPIService, sdrplay_api.dll (C:\Program Files\SDRplay\API\x64)
  та підписані драйвери RSP1/RSP1A/RSP1B/RSP2/RSPduo/RSPdx/RSPdxR2.
  Zadig для SDRplay НЕ потрібен.

  Як увімкнути (окремої галочки немає — RSP знаходиться автоматично):
  1. Підключіть RSP.
  2. Відкрийте SDR Scan Server → «Налаштування» і переконайтеся, що галочка
     «Демо-режим (емулятор)» знята (вона типово знята).
  3. «Зберегти налаштування» → вкладка «Сервер» → «Запустити».
  У журналі: connected to SDRplay API 3.15: SDRplay RSP ...
  На вкладці «Пристрої» RSP буде в списку; якщо він «очікування» — його
  займає інша програма (SDRuno, старий сервер), сервер підключиться сам.

  Параметри config.json:
    backend              : sdrplay
    sdrplay_serial       : ""          (порожньо — перший RSP)
    sdrplay_sample_rate  : 2400000     (2.0…3.2 MS/s)
    sdrplay_ppm          : 0.0
  Запуск без GUI: run-sdrplay.ps1. Шлях до DLL можна задати змінною
  SDRSCAN_SDRPLAY_API.

Справжній Fobos SDR (native libusb, agile firmware):
  1. Вставте Fobos SDR (USB 16d0:132e). Для нього потрібен драйвер WinUSB:
     Zadig → Fobos SDR → WinUSB → Replace Driver (або офіційний драйвер RigExpert).
  2. У сервері галочка «Демо-режим (емулятор)» має бути знята; сервер сам
     знаходить Fobos SDR. libusb-1.0.dll уже є в теці сервера поруч із rtl_tcp.
  3. У журналі: connected to Fobos SDR: Fobos SDR ... (hw 3.0.0, fw ...).
  Параметри config.json:
    backend              : fobos
    fobos_serial         : ""          (порожньо — перший приймач)
    fobos_sample_rate    : 8000000     (rev 2/3: 8/10/12.5/16/20/25/32/40/50 МГц;
                                        rev 4: 8–64 МГц)
  Частоти дискретизації перемикаються у клієнті в меню «Огляд». RF gain
  клієнта (0…50 дБ) керує LNA (0/16/33 дБ) і VGA (крок 2 дБ). Явний запуск:
  run-fobos.ps1; змінні SDRSCAN_FOBOS_SERIAL, SDRSCAN_FOBOS_SAMPLE_RATE.

Справжній HackRF One (native libhackrf):
  1. Вставте HackRF One (USB 1d50:6089). Для нього потрібен драйвер WinUSB:
     Zadig → HackRF One → WinUSB → Replace Driver.
  2. У сервері галочка «Демо-режим (емулятор)» має бути знята; сервер сам
     знаходить HackRF. libhackrf.dll уже є в теці сервера.
  3. У журналі: connected to HackRF: HackRF One ... (fw ...).
  Параметри config.json:
    backend              : hackrf
    hackrf_serial        : ""          (порожньо — перший приймач)
    hackrf_sample_rate   : 8000000     (2–20 МГц: 2, 4, 8, 10, 12.5, 16, 20)
  Частоти дискретизації перемикаються у клієнті в меню «Огляд». RF gain
  клієнта (0…50 дБ) керує LNA (0–40 дБ кроком 8 дБ) і VGA (0–62 дБ кроком
  2 дБ); «Авто» = LNA 24 дБ + VGA 24 дБ. Явний запуск: run-hackrf.ps1;
  змінні SDRSCAN_HACKRF_SERIAL, SDRSCAN_HACKRF_SAMPLE_RATE.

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

  Далі у вікні сервера переконайтеся, що галочка «Демо-режим (емулятор)»
  знята — сервер сам запускає rtl_tcp для кожного підключеного RTL-SDR, а
  кілька донглів зшиваються в ширшу панораму. Натисніть «Зберегти
  налаштування» → «Запустити». На вкладці «Пристрої» видно всі знайдені SDR
  і що кожен робить зараз.

Явний бекенд (не обов'язково, лише config.json / змінні середовища):
  "backend": "rtltcp" — зовнішній rtl_tcp ("rtl_tcp_host", "rtl_tcp_port" /
  SDRSCAN_BACKEND=rtltcp, SDRSCAN_RTL_TCP_HOST, SDRSCAN_RTL_TCP_PORT);
  "backend": "sdrplay" — лише SDRplay ("sdrplay_serial", "sdrplay_sample_rate",
  "sdrplay_ppm"); "backend": "fobos" — лише Fobos SDR ("fobos_serial",
  "fobos_sample_rate"); "backend": "hackrf" — лише HackRF One ("hackrf_serial",
  "hackrf_sample_rate"); "backend": "mock" — примусовий демо-режим. У GUI цих
  перемикачів немає — там лише «Демо-режим (емулятор)».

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
