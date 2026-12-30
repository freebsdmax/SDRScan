# SDR Scan

Система автоматичного сканування радіоефіру на RTL-SDR, SDRplay RSP, RigExpert Fobos SDR і HackRF One:
**сервер** із приймачами шукає, демодулює й записує сигнали, а **нативні клієнти** для Windows,
Linux і Android слухають ефір, керують сервером, аналізують записи й зберігають архів.

- Версія: `0.2.6f` (файл [`VERSION`](VERSION))
- Релізи та готові інсталятори: [GitHub Releases](../../releases/latest)
- **Вікі-довідка (Markdown):** [GitHub Wiki](https://github.com/freebsdmax/SDRScan/wiki)
- **Повний розбір інтерфейсу (анотовані скріншоти всіх вікон):**
  [`docs/wiki/Interface-Guide.md`](docs/wiki/Interface-Guide.md) ·
  [інтерфейс клієнта](docs/wiki/Interface-Client.md) ·
  [інтерфейс сервера](docs/wiki/Interface-Server.md) ·
  [оновлення та перевстановлення](docs/wiki/Updates.md)
- **Методика виявлення й запису каналів:** [Виявлення й запис сигналів](docs/wiki/Detection.md)
- **Онлайн-довідка (HTML):** [freebsdmax.github.io/SDRScan](https://freebsdmax.github.io/SDRScan/)
- Вихідні сторінки вікі: [`docs/wiki`](docs/wiki)
- Офлайн-довідник (PDF/CHM у дистрибутиві): [`docs/help/src`](docs/help/src)
- Протокол і архітектура: [`docs/PROTOCOL.md`](docs/PROTOCOL.md),
  [`docs/ARCHITECTURE.md`](docs/ARCHITECTURE.md)

## Скріншоти

Скріншоти інтерфейсу (Windows WPF; Linux Qt має ті самі вікна, вкладки й діалоги — тому
скріни **уніфіковані**) зроблено на демо-сервері `Mock SDR` із **нумерованими
позначками**. Повний розбір кожного номера й параметра — у
[огляді інтерфейсу](docs/wiki/Interface-Guide.md),
[інтерфейсі клієнта](docs/wiki/Interface-Client.md),
[інтерфейсі сервера](docs/wiki/Interface-Server.md) та
[онлайн-довідці](https://freebsdmax.github.io/SDRScan/help/site/interface.html).
Генератор анотацій — [`tools/ui_docs`](tools/ui_docs/README.md).
Серійні номери приймачів на скріншотах приховано.

### Клієнт (Windows)

| Сканер | Налаштування частот (частота + діапазон, смуги за режимами) |
|---|---|
| ![Сканер](docs/screenshots/client-windows-scanner.png) | ![Налаштування частот](docs/screenshots/client-windows-scanner-settings.png) |

| Спектр і водоспад | Пристрої (ролі й смуги мульти-SDR) |
|---|---|
| ![Спектр і водоспад](docs/screenshots/client-windows-spectrum.png) | ![Пристрої](docs/screenshots/client-windows-devices.png) |

![Аналіз записів](docs/screenshots/client-windows-analysis.png)

### Сервер (Windows)

| Пристрої | Сканування |
|---|---|
| ![Сервер — Пристрої](docs/screenshots/server-windows-devices.png) | ![Сервер — Сканування](docs/screenshots/server-windows-scanning.png) |

| Налаштування | Вікно сервера |
|---|---|
| ![Сервер — Налаштування](docs/screenshots/server-windows-settings.png) | ![Сервер SDR Scan](docs/screenshots/server-windows-gui.png) |

| Діалог оновлення (кнопка «Перевстановити») | Linux Qt-клієнт |
|---|---|
| ![Оновлення SDR Scan](docs/screenshots/client-windows-dialog-update.png) | ![Linux Qt-клієнт](docs/screenshots/client-linux-qt.png) |

### Клієнт (Android)

| Сканер | Спектр і водоспад |
|---|---|
| [<img src="docs/screenshots/client-android-scanner.png" width="260" alt="Сканер (Android)">](docs/screenshots/client-android-scanner.png) | [<img src="docs/screenshots/client-android-spectrum.png" width="260" alt="Спектр і водоспад (Android)">](docs/screenshots/client-android-spectrum.png) |

| Профіль | Записи |
|---|---|
| [<img src="docs/screenshots/client-android-profile.png" width="260" alt="Профіль (Android)">](docs/screenshots/client-android-profile.png) | [<img src="docs/screenshots/client-android-recordings.png" width="260" alt="Записи (Android)">](docs/screenshots/client-android-recordings.png) |

### Сервер (Android)

[<img src="docs/screenshots/server-android.png" width="260" alt="Сервер SDR Scan (Android)">](docs/screenshots/server-android.png)

## Що реалізовано

### Сканування й частоти

- Профіль із окремими частотами й діапазонами (від/до, крок), увімкненням/вимкненням
  точок, назвами та режимами `nfm`, `wfm`, `am`, `usb`, `lsb`, `p25`, `dmr`, `nxdn`,
  `nxdn96`.
- **Крок не пропускає частоти:** ефективний крок діапазону автоматично обмежується
  половиною смуги каналу режиму (`min(крок, смуга/2)`, не менше 1000 Гц). Для AM 9 кГц
  крок 50/100 кГц стає 4.5 кГц, для NFM 12.5 кГц — 6.25 кГц, для WFM 120 кГц крок
  100 кГц — 60 кГц.
- **Смуги під кожен режим** у «Налаштуваннях частот»: NFM, WFM, AM, USB, LSB, P25, DMR,
  NXDN, NXDN96 (кГц). Зберігаються на сервері (`bandwidth_by_mode`) і синхронізуються з
  клієнтами; активний фільтр змінюється лише для поточного режиму.
- **Надійне виявлення:** після перестройки очищається застарілий IQ, вимірювання триває
  щонайменше два блоки, потім блок підтвердження й фільтр шуму (спектральна пласкість).
- **Утримання:** після зникнення знайденого сигналу сервер лишається на частоті ще
  `hang_ms` (поле «Утримання, мс»), у т.ч. якщо сигнал зник до підтвердження запису, і
  продовжує запис, коли сигнал повертається.
- **Розумний запис:** відносний поріг SNR над шумовою дорожкою, pre-roll, мінімальна
  тривалість, стеля тривалості, відкидання рівного шуму.
- **Широкосмуговий сканер:** кілька частот профілю в межах смуги приймача записуються
  одночасно (`wideband_scan_channels`, до 32); ширина плитки — `wideband_tile_percent`
  (0 = авто `min(span·0.84, 16.8 МГц)`, 5…100 = частка поточної смуги); для окремої
  частоти можна увімкнути **«Пошук по смузі»** (`band_search`) — сервер знаходить і
  записує сигнали на їхніх реальних частотах по всьому діапазону приймача. На спектрі й
  водоспаді клієнт показує смугу сканування та активні кандидати/записи
  (`scan_tile`, `active_channels`).
- **Цифровий голос і транкинг:** P25 Phase 1/2, DMR, NXDN48/96 через DSD-FME; у ручному
  режимі — перемикання VFO на голосові канали. На Android-сервері DSD-FME вбудований.
- **SDRplay RSP (native API 3.x):** сервер працює з SDRplay RSP1/RSP1A/RSP1B/RSP2/RSPduo/
  RSPdx/RSPdxR2 без `rtl_tcp` — через `sdrplay_api.dll` (Windows) або
  `libsdrplay_api.so` (Linux). Окремого перемикача в GUI немає: RSP завжди знаходиться
  автоматично; у `config.json` опційно `sdrplay_serial`, `sdrplay_sample_rate`
  (2.0–3.2 MS/s), `sdrplay_ppm` (явний `"backend": "sdrplay"` можна задати вручну).
  Інсталятор сервера Windows містить офіційний **SDRplay API 3.15 + драйвер RSP** (задача
  «SDRplay API 3.15 + RSP driver», увімкнена типово) і встановлює службу
  `SDRplayAPIService` та підписані драйвери RSP.
- **RigExpert Fobos SDR (native libusb):** протокол agile-прошивки (USB `16d0:132e`)
  реалізовано напряму через `libusb-1.0`; підтримуються апаратні ревізії 2.x/3.x
  (8–50 MS/s, до 6 ГГц) і 4.x/Fobos PRO (8–64 MS/s, до 8.8 ГГц), вбудоване керування
  LNA/VGA (0–50 дБ з клієнта), вибір частоти дискретизації в «Огляд» і IQ-запис.
  На USB 2.x (швидкість з'єднання ≤ High Speed) частота дискретизації автоматично
  обмежується **20 MS/s** (вище прилад зависає на всіх ОС); на USB 3.x доступні 50/64 MS/s.
  `config.json`: `fobos_serial`, `fobos_sample_rate`; явний режим `"backend": "fobos"`
  (`run-fobos.sh` / `run-fobos.ps1`). У Windows `libusb-1.0.dll` уже в інсталяторі
  разом із `librtlsdr.dll`; у Linux потрібні `libusb-1.0-0` та udev-правило
  `99-fobos-sdr.rules`. Нативний Android-сервер (APK) відкриває Fobos через OTG:
  у ньому вбудовано `libfobosusb.so` (libusb 1.0.27), а Kotlin USB-шар передає
  файловий дескриптор пристрою Python-ядру; одночасно підтримується один Fobos.
  У Termux залишається запасний запуск `run-fobos.sh`. Потрібна agile-прошивка;
  стокова показується як «очікування» з поясненням. Для Fobos до 64 MS/s клієнти
  дають у «Огляд» 8/10/12.5/16/20/25/32/40/50/64 МГц.
- **HackRF One (native libhackrf):** USB `1d50:6089`, 1–6000 МГц, 2–20 MS/s, 8-бітні
  IQ-семпли; підтримуються LNA (0–40 дБ), VGA (0–62 дБ) і RF-підсилювач через
  діапазон 0–50 дБ клієнта, плавна зміна частоти дискретизації (2/4/8/10/12.5/16/20 МГц),
  IQ-запис і панорама. `config.json`: `hackrf_serial`, `hackrf_sample_rate`; явний
  режим `"backend": "hackrf"` (`run-hackrf.sh` / `run-hackrf.ps1`) або автоматичне
  виявлення (гаряче підключення). У Windows `libhackrf.dll` уже в інсталяторі
  (потрібен WinUSB через Zadig); у Linux — пакет `libhackrf0` і udev-правило
  `99-hackrf.rules`. Нативний Android-сервер (APK) відкриває HackRF через OTG:
  вбудовано `libhackrfusb.so` (libhackrf + libusb 1.0.27), Kotlin передає fd у
  `HACKRF_USB_FD`; одночасно підтримується один HackRF.
- **Ettus/NI USRP B200mini (UHD, Python і Rust ядра):** 70 МГц–6 ГГц,
  1–56 MS/s. На USB 3.0 доступні формати IQ `sc16`/`sc12`/`sc8`; якщо кабель/порт
  не тримає 200+ МБ/с, швидкість можна обмежити через `SDRSCAN_B200_MAX_RATE`,
  наприклад `20000000`. У картці пристрою також доступні
  USB-формат IQ (`wire_format`: `sc12` типово, також `sc16`/`sc8`; або `otw_format=` у `b200_args`),
  USB-буфери (`num_recv_frames` / `recv_frame_size`: Windows — 64 / 12280 типово,
  Linux/macOS — 256 / 16384 типово; UHD приймає `recv_frame_size` до 16360 Б і зводить 16384 до 16360),
  `master_clock_rate` (5–56 МГц, Авто), `clock_source` і `time_source` (`internal`/`external`).
  Windows-міст сам включає WinUSB RAW_IO і округлює передачу до 1024-байтного пакета
  (12280 → 12288 Б); на Windows 50 MS/s sc12 перевірено з Rust-ядром (поодинокі пропуски
  ще можливі, Python-ядро на 50 MS/s не встигає), понад 12280 Б передача ламає потік UHD.
  На Linux/macOS типово виставлено 256×16384, але стабільність на високих Fs у нашій
  програмі ще не перевірялася.
  Windows-інсталятор сервера тепер містить UHD 4.11
  runtime (`uhd.dll`, `libusb-1.0.dll`, MSVC runtime), FPGA-образ B200mini
  (`usrp_b200mini_fpga.bin`, `usrp_b200_fw.hex`), підписаний USB-драйвер
  (`erllc_uhd_b200mini.inf` + каталог) і тихо ставить його в машинне сховище драйверів
  через `pnputil /add-driver ... /install` (для всіх користувачів), а також утиліти
  `uhd_find_devices`, `uhd_usrp_probe`, `uhd_config_info` і зібраний
  `sdrscan-uhd-bridge.exe` (`native/uhd-bridge`). Після встановлення доступні ярлики
  «UHD — знайти USRP» і «UHD — діагностика USRP». На Linux потрібні `uhd-host` +
  `libuhd-dev`/udev-правила; офіційні tarball-збірки містять `bin/sdrscan-uhd-bridge`
  (динамічно лінкується з системною `libuhd`). `config.json`: `b200_serial`,
  `b200_sample_rate` (1–56 МГц, типово 8), `b200_antenna` (`TX/RX` або `RX2`, порожньо —
  типово UHD), `b200_args`; явний режим `"backend": "b200"` або автоматичне виявлення.
  Підтримуються обидва ядра — Python (`tuners/b200.py`) і Rust
  (`tuners/rtltcp.rs::B200Device`), на Windows і Linux. У картці пристрою
  налаштовуються підсилення RX 0–76 дБ, антена (`TX/RX`/`RX2`) та апаратний
  смуговий фільтр (Авто або 0.2–56 МГц); значення зберігаються в `device_gain_profiles`
  і `device_options`. Якщо bridge/UHD відсутні, сервер працює як раніше без B200.
- **RTL-SDR напряму через `librtlsdr`:** Windows-інсталятор містить `librtlsdr.dll`
  (плюс `libusb-1.0.dll` і `libwinpthread-1.dll`), Linux використовує `librtlsdr.so`
  (пакет `librtlsdr0`). Сервер відкриває донгли напряму, без допоміжного `rtl_tcp.exe`;
  `rtl_tcp` лишається лише legacy-фолбеком (якщо `librtlsdr` недоступна) або явним
  бекендом `rtltcp` для віддаленого `rtl_tcp`.
- **Автоматичне виявлення всіх SDR:** сервер завжди знаходить усі підключені RTL-SDR
  (напряму через `librtlsdr`), відкриває всі SDRplay RSP через API, усі Fobos SDR через
  libusb і всі HackRF One через libhackrf. Два й більше приймачів утворюють одну широку
  панораму: ділянки тюнерів (90 % смуги RTL-SDR, 92 % SDRplay) перекриваються,
  вирівнюються за рівнем і зшиваються; VFO/звук/сканер/записи веде приймач, що покриває
  поточну частоту. Наприклад, 3×RTL-SDR 2.4 MS/s дають близько 6.48 МГц, RTL-SDR 2.4 MS/s
  + SDRplay 2.4 MS/s — близько 3.8 МГц. **Демо-режим** вмикається галочкою
  «Демо-режим (емулятор)» (у Rust-ядрі — також коли реальних SDR не знайдено; Python-ядро
  в такому разі чекає гарячого підключення). **Емулятор SDR (mock)** тепер конфігурований:
  вкажіть теку з WAV-файлами (`mock_folder`), кількість віртуальних станцій (`mock_stations`
  1–12), модуляцію (`mock_modulation`: `random`/`am`/`nfm`/`wfm`/`usb`/`lsb`), SNR
  (`mock_snr_db` 5–50, відповідає видимому піку над локальним шумом) і `mock_seed`.
  Усі станції грають **одночасно** (по одному WAV на станцію); коли файл станції
  закінчився, саме ця станція змінює частоту в межах поточної смуги й бере наступний WAV,
  інші станції продовжують грати без змін. Звучить лише станція на вибраній VFO-частоті
  (клік по піку на водоспаді одразу дає звук, центр переміщати не треба). Смуга емулятора — до **50 МГц** (`240000…50000000` Гц) з природним шумом по
  всій смузі; аудіо/спектр генеруються аналітично, тому працює швидко й без
  підтормажувань/клацань. WAV-записи не отримують додаткового синтетичного шуму; шумова
  підлога та SNR малюються на спектрі. Широкосмуговий сканер отримує від емулятора
  справжній IQ і панораму на всій вибраній смузі (до 50 МГц) — частота піка уточнюється
  по IQ, тому станції знаходяться, записуються й проходять фільтр запису/voice-gate як на
  реальному SDR. На 50 МГц синтез IQ у Python-ядрі повільніший за реальний час
  (сканування й запис ідуть, але довше); Rust-ядро значно швидше. Для слабких AM
  (близько 8 дБ) у «Фільтрі запису» є пресет **«Слабкий AM (8 дБ)»** (`weak_am`); gate
  завжди аналізує відфільтроване аудіо, а причини відмови кандидатів пишуться в
  `agent-core.log`. Для слабких AM/NFM/SSB (<14 дБ) gate додатково автоматично пом’якшує
  пороги (коли `weak_enabled`), а шумові кандидати з низьким середнім SNR відсіюються
  достроково. Обидві автоматичні опції вимикаються у «Фільтрі запису»: `trim_lead` —
  обрізання провідної тиші до першого голосового блоку, `auto_weak` — автоматичне
  пом’якшення порогів.
  Налаштовується у вікні «Емулятор SDR…» серверного GUI та в «Налаштуваннях сервера»
  клієнтів (WPF/Qt), а також через `GET/POST /api/mock/config` і `POST /api/mock/reshuffle`
  (обидва ядра — Python і Rust). Якщо тека порожня — генеруються тестові тони; якщо пристрій знайдено, але
  він зайнятий/недоступний, він показується як «очікування» і сервер повторює підключення.
  У клієнтах (Windows/Linux/Android) вкладка **«Пристрої»** показує всі виявлені SDR,
  їхню поточну дію, дозволяє вибрати роль кожного в мульти-SDR (**Спектр** — панорама
  й ручне прослуховування, **Сканер** — пошук/запис сигналів профілю, **Універсальний**)
  та окрему смугу IQ (Fs). Наприклад, Fobos можна залишити на спектрі, а RTL-SDR віддати
  під сканування частот — панорама при цьому не зникає. `GET /api/sdrs` повертає той самий склад.
  **Панорама динамічна:** коли донгл витягнути, він одразу виключається зі зшивання й
  ширина зменшується (для одного приймача — до його повної смуги); після повторного
  підключення сервер перевідкриває RTL-SDR через `librtlsdr` (або перезапускає `rtl_tcp`
  у legacy-фолбеку) / перевідкриває RSP і знову розширює
  панораму. Якщо сервер стартував з одним донглом, а потім підключили другий RTL-SDR або
  SDRplay RSP — фоновий спостерігач (кожні 2 с) сам додає його в панораму без перезапуску
  сервера. Перекриття для двох приймачів налаштовується полем `multi_overlap_percent`
  (0–50 %, типово 25 %; 0 % → 4.32 МГц для 2×RTL 2.4, менше — ширше, але VFO в центрі
  ближче до краю смуги). Клієнти Windows, Linux і Android при втраті зв'язку
  автоматично перепідключаються кожні 5 с, очищають застарілу помилку після відновлення
  стану й у меню «Огляд» дають вибір частот для одного приймача або перекриття
  0/10/25/50 % для кількох. Автоматичне об'єднання кількох RTL-SDR доступне на
  Windows, Linux і Android (на Android — через OTG/USB-хаб; Android-сервер сам відкриває
  RTL-SDR через вбудований `librtlsdr` і передає ядру локальні потоки, сумісні з `rtl_tcp`,
  оновлюючи панораму при підключенні/відключенні донгла без перезапуску сервера).
- **SDRplay RSP на Android (лише arm64):** основний APK `SdrScan-Server.apk` містить офіційні Linux ARM64 файли SDRplay API 3.15 (`libsdrplay_api.so.3.15`, `sdrplay_apiService`) і запускає їх в окремому glibc-процесі (вбудований glibc 2.35 + shim для `shm_open` і USB-fd). Сервер отримує 16-бітний IQ через локальний TCP-місток; RSP працює паралельно з RTL-SDR у спільній панорамі, а режим A/B стосується лише RTL-SDR. Якщо RSP після завантаження прошивки перераховується (наприклад RSP1 `1df7:2500`), сервер автоматично перезапускає місток на новому USB-fd. Потрібен 64-бітний ARM-телефон; x86_64-емулятор SDRplay не підтримує. Для 32-бітних ARM (`armeabi-v7a`) є окремий APK `SdrScan-Server-no-sdrplay.apk` **без підтримки SDRplay RSP** (RTL-SDR, Fobos SDR, HackRF One працюють); у застосунку він називається «SDR Scan Server (без SDRplay RSP)», тоді як основний — «SDR Scan Server (SDRplay RSP)». Використання файлів SDRplay регулюється EULA SDRplay (див. `android-usb/sdrplay/vendor/sdrplay_linux_api_arm64/LICENSE-sdrplay.txt`).
- **ProScan:** імпорт/експорт CSV/HTML, дедуплікація, очищення списку.

### Спектр, IQ і аналіз

- **Спектр і водоспад:** відносна шкала дБ над шумом, усереднення 1–12, «Рівний шум»,
  програмний VFO (клік/перетягування), панорама 240 кГц…3.2 МГц (HackRF — 2…20 МГц, Fobos — 8…64 МГц), FFT 256–2048,
  зум/контраст/зсув, RF gain із «Авто», поріг SNR жовтою лінією, перетягування смуги й
  роздільника.
- Панель **«ВИГЛЯД»** на вкладці «Спектр» (де галочка «Рівний шум») має такий самий
  розмір, відступи й повзунки, як панель на вкладці «Аналіз записів».
- **IQ-записи:** запис сирого IQ-потоку з донгла (кнопка «⏺ IQ»), список і
  керування IQ-записами, налаштовувана тека IQ (сервер і клієнт). У мульти-SDR
  можна писати IQ з одного або **кількох приймачів одночасно**: якщо в спектрі
  підключено кілька SDR, клієнт показує вікно з прапорцями (ім’я, драйвер, Fs,
  діапазон частот; є кнопка «Усі приймачі»). Кожен приймач пише власний IQ-потік
  у свій файл, а не зшиту панораму. **Назва файлу містить діапазон частот запису**
  (`YYYY-MM-DD_HH-MM-SS_<low>-<high>MHz.cu8`); у метаданих зберігаються
  `device_id`, `device_name`, `freq_low_hz`, `freq_high_hz`.
- **Аналіз записів:** WAV та IQ — осцилограма, спектрограма, відтворення, FFT,
  перетягуваний роздільник, зум/контраст/зсув/гучність, частотна лінійка IQ,
  демодуляція IQ, скан IQ-файлу, офлайн-аналіз локальних файлів без сервера.

### UVD-декодер (740 МГц)

- Окрема вкладка **«UVD-декодер»** на сервері (Windows/Linux) і клієнтах (Windows/Linux/Android):
  стан приймача, лічильник і таблиця останніх повідомлень (час, тип, дані, сирий код).
- **Вибір сканера — у вкладці «Пристрої»:** роль **«UVD-декодер (740 МГц)»** призначається
  одному SDR. Якщо сканер не вибраний або відключений, декодер не працює.
- Вибраний приймач автоматично настроюється на **740 МГц** (2 MS/s; Fobos — 8 MS/s із
  програмною децимацією до 2 MS/s) і не бере участі в панорамі/скануванні.
- Декодуються повідомлення протоколу УВД (за форматом dump740): **ZK1** (код), **ZK2**
  (висота абсолютна/відносна, паливо), **ZK3** (швидкість, курс); зберігаються останні
  100 повідомлень.

### Записи й клієнти

- **WAV 16 кГц моно PCM16**; сервер пише завжди, навіть без клієнтів (shadow-режим);
  клієнти довантажують пропущене через REST (з `Range`).
- **Списки записів** фіксованої висоти з власною прокруткою: кнопки відтворення, паузи й
  збереження завжди знизу.
- **Пауза/продовження** відтворення для серверних і локальних записів (спільна кнопка
  «⏸ Пауза» / «▶ Продовжити»).
- Активний серверний запис показує живий час `● запис Xs` (оновлення кожні 0.5 с);
  скасовані записи зникають зі списку.
- **Сортування локальних записів** за реальним часом (UTC) — виправлено для Windows і
  Android; записи з частотою 0 прибираються з індексу (аудіофайли не видаляються).
- **Смуги й крок:** числові поля центровані, з достатньою шириною; підписи одиниць
  узгоджені — **кГц** (Windows і Linux-клієнт).
- **Кілька клієнтів** одночасно; повільні не гальмують сканер.
- **Оновлення:** кнопка «⟳ Оновлення» відкриває діалог вибору цілі (клієнт або сервер)
  і каналу (стабільний/бета) з тихим оновленням; якщо версія збігається з останнім
  релізом каналу, кнопка стає **«Перевстановити»** й ставить ту саму версію поверх
  поточної (конфігурація та записи зберігаються).
- **Без веб-інтерфейсу:** сервер обслуговує лише нативні клієнти; IP і порт вводяться
  окремими полями.

## Швидкий старт

1. **Донгл:** RTL-SDR — Windows: драйвер WinUSB через Zadig (меню Пуск → SDR Scan Server →
   Zadig); Linux — `sudo apt install rtl-sdr`; Android — OTG-перехідник. **SDRplay RSP:**
   Windows — інсталятор сервера ставить SDRplay API 3.15 + драйвер RSP (задача увімкнена
   типово), Zadig для RSP не потрібен; Linux — офіційний SDRplay API Linux 3.15; Android
   (arm64, `SdrScan-Server.apk`) — офіційний Linux ARM64 API уже в APK, окремий glibc-місток стартує автоматично
   при підключенні RSP (режим A/B не впливає на SDRplay). На 32-бітному Android
   (`armeabi-v7a`) використовуйте `SdrScan-Server-no-sdrplay.apk` — без підтримки SDRplay RSP.
2. **Сервер:** встановіть `Сервер\Windows\SDRScan-Server-Setup.exe` (або Linux tar.gz /
   Android APK) і запустіть. Windows: вкладка «Сервер» → **▶ Запустити**. Автоматичне
   виявлення всіх RTL-SDR і SDRplay RSP працює завжди; на вкладці «Налаштування» має бути
   знята єдина галочка «Демо-режим (емулятор)». Linux: `./run.sh` (або вікно сервера
   Qt 6: `./install-gui.sh` → `./run-gui.sh`; GTK-версія — `./install-gui.sh --gtk` /
   `SDRSCAN_SERVER_GUI=gtk ./run-gui.sh`). Демо-режим вмикається
   лише цією галочкою або коли реальних SDR немає; склад приймачів і що кожен робить зараз
   видно на вкладці **«Пристрої»**. На Windows сервером керує фоновий **агент**
   `sdrscan-agent.exe` (це звичайний процес у сесії користувача, не служба Windows; він
   автозапускається при вході в систему, а GUI сервера/клієнт також піднімають його
   автоматично, якщо він не запущений). Ядро сервера — дочірній процес агента; якщо агент
   недоступний, перевірте процес `sdrscan-agent.exe` або запустіть його вручну з
   `C:\Program Files\SDR Scan Server\` (є ярлик у меню «Пуск» → SDR Scan Server → SDR Scan Agent).
3. **Клієнт:** встановіть `Клієнт\Windows\SDRScan-Client-Setup.exe` (або Linux/Android),
   введіть IP і порт `47391` → **Підключитись**.
4. **Сканування:** «▸ Налаштування частот» → додайте **＋ Частота** / **＋ Діапазон**,
   за потреби змініть **крок**, **смуги за режимами** й **утримання** → **Застосувати** →
   **▶ Сканувати**.
5. **Ручний прийом:** введіть частоту в MHz, виберіть режим (FM 88–108 — `wfm`) →
   **Налаштувати** → **Live**.

Детальні інструкції для кожної платформи та функції — у
[вікі-довідці](https://github.com/freebsdmax/SDRScan/wiki),
[онлайн-довідці (HTML)](https://freebsdmax.github.io/SDRScan/) та
[`docs/help/src`](docs/help/src).

## Платформи

| Компонент | Платформа | Технології |
|---|---|---|
| Сервер | Windows 10/11 x64 | Python core (PyInstaller) або Rust core (`sdrscan-server-rust.exe`; вибір у налаштуваннях), GUI C#/WPF, `librtlsdr.dll` (напряму), libhackrf, native SDRplay API 3.15; legacy `rtl_tcp` — лише фолбек |
| Сервер | Linux | Rust core `sdrscan-server-rust` (типово; `run.sh`/GUI/systemd), Python 3.10+, FastAPI/uvicorn, numpy — запасне ядро (`run-python.sh`), `librtlsdr.so` (напряму) / SDRplay API / libhackrf, systemd; вікно сервера PySide6 / Qt 6 (GTK4 — запасне) |
| Сервер | Android 8+ | Kotlin/Compose, Chaquopy, JNI `librtlsdr`, вбудований DSD-FME |
| Клієнт | Windows 10/11 x64 | C#/WPF (.NET 8), NAudio |
| Клієнт | Linux | Python, PySide6 / Qt 6 Widgets, QtMultimedia, NumPy (основний; повний набір функцій Windows-клієнта); GTK4 + GStreamer — запасний |
| Клієнт | Android 8+ | Kotlin/Jetpack Compose, AudioTrack, foreground service |

## Структура репозиторію

```
rust-server/           Rust-порт ядра сервера (crate sdrscan-server; той самий REST/WS-протокол)
server/
  core/app/            Python-ядро сервера (REST, WebSocket, сканер, RTL-SDR/SDRplay, IQ, DSD, записи)
  windows-gui/         GUI сервера Windows (C#/WPF)
  android-app/         Android-сервер (Kotlin + Chaquopy + JNI librtlsdr + DSD-FME)
  linux/               скрипти встановлення/запуску/systemd + вікна сервера Qt 6 (sdrscan_server_qt/) і GTK4 (sdrscan_server_gtk/)
client/
  windows/SdrScan.Wpf/ Windows-клієнт (C#/WPF + NAudio)
  linux/sdrscan_qt/    Linux-клієнт (Python + PySide6 / Qt 6 — основний, повний набір функцій)
  linux/sdrscan_gtk/   Linux-клієнт (Python/GTK4/GStreamer — резервний)
  android/             Android-клієнт (Kotlin/Compose)
shared/                спільні бібліотеки (ProScanList/UpdateChecker C#, proscan.py для Linux)
tools/                 збірка Windows, документації (ui_docs — анотовані скріншоти), дистрибутива, release notes
docs/                  wiki/, help/src, PROTOCOL.md, ARCHITECTURE.md, screenshots/ (+ raw/), releases/
installer/windows/     Inno Setup інсталятори
```

## Збірка

Потрібні: .NET 8 SDK, Python 3.11+ (для Windows — 3.13), Rust stable (cargo) для
Rust-сервера, Node.js 22+, Inno Setup 6, JDK 17 + Android SDK (API 34) для APK,
Edge для PDF, PyMuPDF для build_docs. Офлайн-збірка Rust: `-Offline` (залежності
мають бути в локальному кеші cargo).

```powershell
# версія в усіх файлах
python tools\set_version.py 0.2.6f

# Windows: клієнт, сервер GUI, PyInstaller-сервер, Rust-сервер (sdrscan-server-rust.exe), інсталятори
powershell -ExecutionPolicy Bypass -File tools\build_windows.ps1
# офлайн-варіант збірки (cargo --offline): додати -Offline

# Rust-сервер окремо (Windows/Linux)
cargo build --release --locked --manifest-path rust-server\Cargo.toml

# Android (release підписується через env KEYSTORE_FILE/KEYSTORE_PASSWORD/KEY_ALIAS/KEY_PASSWORD)
cd client\android && .\gradlew.bat assembleRelease
cd server\android-app && .\gradlew.bat assembleRelease

# документація (PDF + CHM) і дистрибутив
python tools\make_distrib.py
```

Release-нотатки для GitHub генеруються з [`docs/releases/<версія>.md`](docs/releases/)
(наприклад [`v0.2.6a.md`](docs/releases/v0.2.6a.md)) командою `tools/release_notes.py`
(її викликає CI на тезі `v*`).

## Безпека

Автентифікації й шифрування немає: сервер слухає `0.0.0.0:47391` і призначений для
довіреної локальної мережі. Для доступу через інтернет використовуйте VPN.

## Ліцензія

SDR Scan розповсюджується під **GNU General Public License v3.0 або пізнішої версії**
(`GPL-3.0-or-later`). Повний текст ліцензії — у файлі [`LICENSE`](LICENSE).

Copyright (C) 2026 freebsdmax (SDR Scan).

Ви можете використовувати, змінювати й розповсюджувати цей код за умовами
GPL-3.0-or-later. Сторонні компоненти, що входять до складу збірок, мають власні
ліцензії; їхній перелік і повідомлення про авторські права наведено в
[`THIRD-PARTY-NOTICES.md`](THIRD-PARTY-NOTICES.md).
