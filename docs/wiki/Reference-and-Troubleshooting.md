# Довідник і типові проблеми

## REST API

Базовий URL: `http://IP-сервера:47391`. Відповіді — JSON.

| Метод | Шлях | Опис |
|---|---|---|
| GET | `/api/health` | `ok`, `version`, `uptime_s`, `backend` (`auto`-результат: `rtlsdr` — прямий librtlsdr, `rtltcp` — legacy/віддалений, `sdrplay`/`fobos`/`hackrf`/`multi`/`mock`), `device`, `devices`, `clients`, `recordings`, `engine` |
| GET | `/api/status` | Поточний стан сканера: `state`, `freq`, `mode`, `rssi`, `snr`, `noise_floor`, `bandwidth_hz`, `bandwidth_by_mode`, `squelch_db`, `profile`, `device`, `decoder`, `sample_rate`, `fft`, `spectrum_avg`, `spectrum_flatten`; для кількох SDR — `devices`, `multi: true` |
| GET | `/api/sdrs` | Список задіяних SDR; у мульти-SDR режимі — по елементу на приймач із `role` (`active`/`panorama`), `connected`, `center_hz`, `slice_offset_hz`, `span_hz`, `usable_hz`, `psd_age_ms`, `error` |
| GET | `/api/clients` | Підключені WebSocket-клієнти |
| GET/POST | `/api/profile` | Отримати / замінити профіль (зберігає `profile.json`, розсилає клієнтам) |
| GET | `/api/recordings` | Список записів (новіші зверху); `since_ms`, `since`, `limit` (200/2000) |
| GET | `/api/recordings/{id}` | Метадані запису |
| GET | `/api/recordings/{id}/audio` | WAV-потік із підтримкою `Range` |
| DELETE | `/api/recordings/{id}` | Видалити запис із сервера |
| GET/POST | `/api/iq/recordings_dir` | Отримати / змінити теку IQ-записів (`path`, порожньо — типова) |
| GET | `/api/iq/recordings` | Список IQ-записів |
| POST | `/api/iq/record/start`, `/api/iq/record/stop`, `/api/iq/record/status` | Керування живим IQ-записом |
| DELETE | `/api/iq/recordings/{id}` | Видалити IQ-запис |
| POST | `/api/iq/recordings/{id}/open` | Відкрити теку IQ-запису на сервері |
| POST | `/api/iq/open` | Завантажити й відкрити IQ-файл (`name`, `format`, `sample_rate`, `center_freq`) |
| GET / DELETE | `/api/iq/{id}` | Метадані IQ-сесії / закрити сесію |
| GET | `/api/iq/{id}/spectrum`, `/waterfall`, `/audio`, `/scan` | Аналіз IQ-сесії: спектр, водоспад, демодуляція, скан |

Повний перелік і формати — [`docs/PROTOCOL.md`](../PROTOCOL.md).

## WebSocket

`ws://IP:47391/ws`. Текстові повідомлення — JSON із полем `type`; аудіо — PCM16
16 кГц моно little-endian (спочатку JSON `audio`, одразу за ним бінарний кадр).

### Клієнт → сервер

| `type` | Поля | Дія |
|---|---|---|
| `start` / `stop` | — | Почати / зупинити сканування |
| `tune` | `freq` (Гц), `mode` | Ручне налаштування (стан `listening`) |
| `record` | `on` | Ручний запис поточної частоти |
| `spectrum_config` | `fft`, `avg`, `flatten` | Параметри панорами/водоспаду (спільні, зберігаються) |
| `bandwidth` | `hz` (500…250000), `mode` | Смуга демодулятора для режиму; зберігається в `bandwidth_by_mode`; активний фільтр змінюється лише для поточного режиму |
| `sample_rate` | `hz` (240000…`max_sample_rate`) | Частота дискретизації донгла = ширина огляду; у мульти-SDR режимі з одним підключеним приймачем задає його частоту (меню «Огляд» як для одиночного SDR); з двома й більше — сумарна ширина обчислюється сервером і змінюється через `multi_overlap` |
| `multi_overlap` | `percent` (0…50) | У мульти-SDR режимі з 2+ приймачами — перекриття двох внутрішніх ділянок; сервер одразу перебудовує панораму/переналаштовує приймачі й зберігає `multi_overlap_percent`. Значення за замовчуванням 25 %, 0 % дає максимум ширини |
| `offset` | `hz` | Зсув програмного VFO відносно спільного центру панорами (LO); у мульти-SDR режимі VFO обслуговує той приймач, чия ділянка його покриває |
| `noise_gate` | `on` | Увімкнути/вимкнути фільтр шуму |
| `gain` | `db` (0…50 або `auto`/`null`) | RF gain RTL-SDR (напряму через `librtlsdr` або legacy `rtl_tcp`), зберігається в `rtl_gain` |
| `profile` | `profile` | Замінити профіль і зберегти |
| `status` | — | Попросити `state` |
| `hello`, `ping` | — | Ігноруються (сумісність) |

### Сервер → клієнт

| `type` | Зміст |
|---|---|
| `hello` | `server`, `version`, `device`, `devices`, `profile`, `state`, `recordings_total` |
| `state` | Поточний стан + `fft`, `bandwidth_hz`, `bandwidth_by_mode`, `sample_rate`, `spectrum_avg`, `spectrum_flatten`, `squelch_db`, `noise_gate`, `decoder`; у мульти-SDR режимі — `devices`, `multi`, `span_choices`, `panorama_slices` (повна сумарна смуга без обрізання нерівних приймачів) |
| `profile` | Підтвердження застосованого профілю |
| `signal_start` | `recording` — почався запис (сигнал або ручний) |
| `audio` | `rec_id`, `seq`, `sr`, `rssi` — перед бінарним кадром |
| `signal_end` | `recording` — запис завершено, файл збережено |
| `signal_discard` | `rec_id` — запис коротший за `min_signal_ms`, файл видалено |
| `spectrum` | `freq` (LO), `tuned` (VFO), `offset`, `mode`, `sr` (ширина панорами; у мульти-SDR — сумарна), `bins`, `lo`, `hi`, `squelch_db`, `data` (base64) |
| `warn`, `error` | `message` |

## config.json (сервер)

| Поле | Типово | Опис |
|---|---|---|
| `host` | `"0.0.0.0"` | Адреса прослуховування |
| `port` | `47391` | Порт сервера |
| `backend` | `"auto"` | `auto` (RTL-SDR напряму через `librtlsdr`, SDRplay RSP через API, Fobos, HackRF; широка панорама для 2+) / `mock` (демо-режим) / явні `rtlsdr`, `rtltcp` (legacy/віддалений `rtl_tcp`), `sdrplay`, `fobos`, `hackrf` — лише вручну в `config.json` |
| `server_engine` | `"rust"` | Ядро, яке запускає вікно сервера Windows: `rust` (`sdrscan-server-rust.exe`, типово) або `python` (`sdrscan-server.exe`); перемикається галочкою «Ядро сервера: Rust» у налаштуваннях GUI |
| `auto_rtl_tcp` | `true` | Лише legacy-фолбек: у режимі `auto` запускати локальний `rtl_tcp`, якщо `librtlsdr` недоступна (у звичайному `auto` з `librtlsdr` не використовується) |
| `multi_overlap_percent` | `25.0` | Перекриття двох внутрішніх ділянок для парної кількості приймачів, 0–50 %. Менше — ширша панорама (0 % → 4.32 МГц для 2×RTL 2.4), але VFO в центрі ближче до краю смуги |
| `rtl_tcp_exe` | `""` | Шлях до `rtl_tcp.exe` / `rtl_tcp` для legacy-фолбеку; порожньо — пошук поруч із сервером, у `vendor/windows-rtlsdr` або в `PATH` |
| `sdrplay_serial` | `""` | Серійний номер SDRplay RSP для явного бекенда `sdrplay` (порожньо — перший знайдений) |
| `sdrplay_sample_rate` | `2400000` | Частота SDRplay 2.0–3.2 MS/s |
| `sdrplay_ppm` | `0.0` | Корекція частоти SDRplay, ppm |
| `rtl_tcp_host`, `rtl_tcp_port` | `"127.0.0.1"`, `1234` | Адреса `rtl_tcp` для legacy-фолбеку/явного `rtltcp`; у звичайному `auto` з `librtlsdr` не використовується |
| `rtl_sample_rate` | `240000` | Початкова частота IQ для RTL-SDR (`librtlsdr` або `rtl_tcp`; далі діє спільна `sample_rate`) |
| `rtl_gain` | `"auto"` | RF gain RTL-SDR: `auto` (AGC) або число дБ (для прямого `librtlsdr` і `rtl_tcp`-фолбеку) |
| `device_options` | `{}` | Додаткові апаратні налаштування за id приймача: `bias_tee`, `baseband_filter_hz`, `ppm`, `offset_tuning`, `direct_sampling`, `digital_agc` |
| `noise_gate` | `true` | Фільтр спектральної пласкості |
| `noise_flatness` | `0.50` | Поріг пласкості |
| `wideband_scan_channels` | `3` | Багатоканальний широкосмуговий сканер: скільки частот профілю одночасно слухати в поточній смузі RTL-SDR (0…32; 0/1 — вимкнути) |
| `wideband_scan_dwell_ms` | `120` | Скільки мс стояти на смузі, якщо жоден канал не активний (50…10000) |
| `wideband_peak_scan` | `true` | Піковий режим: спершу шукати піки PSD по всій плитці, потім демодулювати лише канали вище squelch |
| `wideband_peak_observe_ms` | `500` | Період оновлення піків PSD у піковому режимі (100…5000 мс) |
| `wideband_tile_percent` | `0` | Ширина wideband-плитки у % поточної смуги приймача: `0` = авто `min(span·0.84, 16.8 МГц)`; `5…100` = `span·pct/100` (напр. 84 при 50 МГц → 42 МГц); значення <5 нормалізуються в `0` |
| `wideband_nearest_peak` | `false` | Піковий режим: `true` — серед точок профілю, що бачать один видимий пік, брати найближчу до центру піка (галочка «Частота найближче до піка» в клієнті); `false` — попередня поведінка (найнижча частота плато) |
| `data_dir` | `""` | Тека даних (порожньо — типова) |
| `iq_recordings_dir` | `""` | Тека IQ-записів (порожньо — `data/iq_recordings`) |
| `retention_hours` | `72` | Годин зберігання записів |
| `max_record_seconds` | `300` | Серверна стеля запису (профіль 0 = це значення) |
| `spectrum_fft` | `1024` | FFT панорами |
| `sample_rate` | `2400000` | Ширина огляду одного приймача (у мульти-SDR — бажана частота кожного; сумарна ширина обчислюється автоматично) |
| `bandwidth_by_mode` | `{wfm:200000, dmr:12500, nxdn:8000, nxdn96:12500}` | Смуги за режимами (Гц); решта — типові |
| `spectrum_avg`, `spectrum_flatten` | `8`, `false` | Усереднення й «Рівний шум» (типово вимкнено: панорама показує сирий PSD, як в IQ-запису) |
| `dsd_trunking`, `dsd_channel_map`, `dsd_group_list` | `true`, `""`, `""` | DSD-FME транкинг |

Змінні середовища (мають вищий пріоритет): `SDRSCAN_HOST`, `SDRSCAN_PORT`,
`SDRSCAN_BACKEND`, `SDRSCAN_AUTO_RTL`, `SDRSCAN_RTL_TCP_EXE`,
`SDRSCAN_MULTI_OVERLAP`,
`SDRSCAN_RTL_TCP_HOST`, `SDRSCAN_RTL_TCP_PORT`,
`SDRSCAN_SDRPLAY_SERIAL`, `SDRSCAN_SDRPLAY_SAMPLE_RATE`, `SDRSCAN_SDRPLAY_PPM`,
`SDRSCAN_SDRPLAY_API`,
`SDRSCAN_RTL_SAMPLE_RATE`, `SDRSCAN_RTL_GAIN`, `SDRSCAN_RTL_DLL` (шлях до `librtlsdr`), `SDRSCAN_NOISE_GATE`,
`SDRSCAN_NOISE_FLATNESS`, `SDRSCAN_WIDEBAND_SCAN_CHANNELS`,
`SDRSCAN_WIDEBAND_SCAN_DWELL_MS`, `SDRSCAN_WIDEBAND_PEAK_SCAN`,
`SDRSCAN_WIDEBAND_PEAK_OBSERVE_MS`, `SDRSCAN_WIDEBAND_TILE_PERCENT`,
`SDRSCAN_WIDEBAND_NEAREST_PEAK`,
`SDRSCAN_DATA`, `SDRSCAN_CONFIG`, `SDRSCAN_STATE`,
`SDRSCAN_HOME`, `SDRSCAN_MAX_RECORD_SECONDS`, `SDRSCAN_RETENTION_HOURS`,
`SDRSCAN_DSD_TRUNKING`, `SDRSCAN_DSD_CHANNEL_MAP`, `SDRSCAN_DSD_GROUP_LIST`,
`SDRSCAN_IQ_RECORDINGS_DIR`.

## profile.json

```json
{
  "name": "default",
  "entries": [
    {"kind": "freq",  "freq": 145500000, "mode": "nfm", "name": "VHF call", "enabled": true, "step": 12500, "band_search": false},
    {"kind": "range", "start": 433050000, "end": 433550000, "step": 25000,
     "mode": "nfm", "name": "PMR446", "enabled": true}
  ],
  "squelch_db": 8.5,
  "min_signal_ms": 400,
  "hang_ms": 1200,
  "settle_ms": 60,
  "measure_ms": 80,
  "max_record_seconds": 0
}
```

Частоти й `step` — у Гц; `max_record_seconds: 0` = серверне значення. Ефективний крок
діапазону = `min(step, bandwidth(mode) / 2)`, але не менше 1000 Гц.
`band_search: true` (лише для `kind: "freq"`) — повносмуговий пошук: LO ставиться на `freq`
запису, сервер знаходить на відображуваній панорамі піки вище `squelch_db` і записує сигнали
по всьому діапазону приймача `±span/2` на їхніх реальних частотах (уточнених по сирому IQ);
для діапазонів поле ігнорується.

## Файли й теки

| Windows | Linux | Призначення |
|---|---|---|
| `%LOCALAPPDATA%\SdrScan\config.json` | `sdrscan-server-linux/config.json` | Налаштування сервера |
| `%LOCALAPPDATA%\SdrScan\server-gui.json` | `~/.config/sdrscan/server-gui.json` | Налаштування вікна сервера |
| `%LOCALAPPDATA%\SdrScan\state.json` | `sdrscan-server-linux/state.json` | Стан для вікна сервера |
| `%LOCALAPPDATA%\SdrScan\data\profile.json` | `…/data/profile.json` | Профіль сканування |
| `%LOCALAPPDATA%\SdrScan\data\sdrscan.sqlite3` | `…/data/sdrscan.sqlite3` | База записів |
| `%LOCALAPPDATA%\SdrScan\data\audio\…` | `…/data/audio/…` | WAV-записи |
| `%LOCALAPPDATA%\SdrScan\data\iq_recordings\` | `…/data/iq_recordings/` | IQ-записи (типово) |
| `%LOCALAPPDATA%\SdrScan\settings.json` | `~/.config/sdrscan/client.json` | Налаштування клієнта |
| `%LOCALAPPDATA%\SdrScan\autostart` | `~/.config/autostart/sdrscan-server-gui.desktop` | Автозапуск вікна сервера Linux (за бажанням) |
| `%LOCALAPPDATA%\SdrScan\recordings\` | `~/.local/share/sdrscan/recordings/` | Локальні записи |
| `%LOCALAPPDATA%\SdrScan\index.json` | `~/.local/share/sdrscan/index.json` | Індекс локальних записів |

## Типові проблеми

### Сервер не бачить донгл

- **SDRplay RSP (Windows):** перевірте, що інсталятор сервера встановив SDRplay API
  3.15 + драйвер (служба `SDRplayAPIService` запущена, `C:\Program Files\SDRplay\API\x64\sdrplay_api.dll`
  існує, у Диспетчері пристроїв RSP — `SDRplay RSP...`). У вікні сервера на вкладці
  «Налаштування» має бути знята галочка «Демо-режим (емулятор)»; для RSP не потрібен
  WinUSB через Zadig. Якщо API встановлено в інше місце, задайте `SDRSCAN_SDRPLAY_API`
  або перевстановіть SDRplay API 3.15. На вкладці «Пристрої» RSP має бути в списку; якщо
  він «очікування» — його зайняла інша програма (SDRuno, старий сервер тощо).
- **RTL-SDR (Windows):** перевірте драйвер WinUSB через Zadig саме для `Bulk-In, Interface 0`;
  зніміть «Демо-режим (емулятор)», збережіть налаштування й перезапустіть сервер.
  Спробуйте інший USB-порт (USB 2.0, без хаба). У теці сервера має бути `librtlsdr.dll`
  (інсталятор копіює його з `vendor\windows-rtlsdr`); у журналі `auto` — рядок
  `auto: using librtlsdr directly for N RTL-SDR dongle(s)`. Якщо `librtlsdr.dll` не
  знайдено, сервер переходить на legacy-фолбек `rtl_tcp.exe` (`rtl_tcp for RTL-SDR #0 ...`);
  явний бекенд `rtltcp` для зовнішнього `rtl_tcp` задається в `config.json`/`SDRSCAN_BACKEND`.
- **Кілька SDR / витягнули, вставили чи підключили новий донгл:** `/api/sdrs` і
  вкладка «Пристрої» показують кожен приймач, роль (`active`/`panorama`) і стан. Коли
  донгл витягнути, він одразу виключається зі зшивання, і ширина панорами зменшується
  (для одного приймача — до його повної смуги, напр. 2.4 МГц). Після повторного
  підключення сервер перевідкриває RTL-SDR через `librtlsdr` (або перезапускає `rtl_tcp`
  у legacy-фолбеку) / перевідкриває RSP і знову
  розширює панораму. Якщо сервер стартував з одним донглом, а потім підключили другий
  RTL-SDR або SDRplay RSP — він автоматично знаходиться (опитування кожні 2 с) і
  додається в панораму без перезапуску сервера. Перезапуск потрібен лише якщо
  Rust-ядро стартувало без реальних SDR (у демо-режимі Mock SDR). Ширину перекриття для двох
  приймачів можна змінити полем «Перекриття панорами, %» (0–50, типово 25). Якщо клієнт
  Windows втратив зв'язок із сервером, він сам повторює підключення кожні 5 с.
- **Linux:** `rtl_test -t` (пакет `rtl-sdr`); користувач у `plugdev`; встановіть
  `librtlsdr0` — у режимі `auto` сервер відкриває RTL-SDR напряму через `librtlsdr.so`,
  без `rtl_tcp`. `rtl_tcp -a 127.0.0.1 -p 1234 &` потрібен лише для явного бекенду
  `rtltcp`/віддаленого `rtl_tcp` або як legacy-фолбек, якщо `librtlsdr` недоступна.
- **Android:** перевірте OTG-перехідник і кабель, натисніть «Оновити»; дозвольте USB
  («Завжди дозволяти»); режим **B** або **A**, не «Емулятор».

### Клієнт не підключається (`offline`)

1. Сервер запущено? Перевірте `http://IP:47391/api/health` з іншого пристрою.
2. Введіть IP і порт окремими полями, без `http://`.
3. Windows Firewall: вхідне правило TCP 47391 для приватної мережі; мережа має бути
   «Приватна».
4. Роутер: вимкніть AP/guest isolation; VPN — вимкніть або додайте локальну мережу в
   винятки.

### Немає записів сигналів

- Перевірте, що точки профілю увімкнені й профіль застосований.
- Знизьте **Поріг SNR, дБ** (напр. з 8.5 до 5) або зменшіть **Мін. сигнал, мс**.
- Фільтр шуму навмисно не записує рівний шум — перевірте ручним записом (**● Запис**).
- Перевірте **Макс. запис, с** (0 — серверне значення, типово 300 с).
- Якщо стоїть великий крок (50/100 кГц) — сервер сам ущільнить його за смугою режиму;
  переконайтеся, що смуга режиму не задана занадто вузькою.

### Сигнал зник, а сканер не переходить далі / переходить занадто швидко

- Час утримання задається полем **Утримання, мс** (`hang_ms`): після зникнення сигналу
  сервер лишається на частоті ще цей час і повертається до запису, якщо сигнал з'явився
  знову. Збільште значення для довших пауз у мовленні.

### RSSI майже завжди близький до 0

- Це наслідок `rtl_gain: "auto"`. Задайте фіксоване підсилення (напр. `28.0` дБ) у
  налаштуваннях сервера або повзунком RF gain у клієнті.

### Записи не з'являються в клієнті

- Натисніть **⟳ Синхронізувати**. Сервер зберігає записи лише `retention_hours` годин
  і видаляє їх після синхронізації, якщо увімкнено «Видаляти з сервера після
  синхронізації».

### Локальні записи не в тому порядку

- Сортування виконується за реальним часом (UTC), а не за текстовими полями з різними
  часовими поясами. Якщо порядок усе ще збився — оновіть клієнт і сервер до актуальної
  версії (див. [Оновлення та перевстановлення](Updates)).

### У списку були записи з частотою 0 MHz

- Старі фрагменти без відновлюваної частоти прибираються з індексу під час запуску
  клієнта; самі аудіофайли не видаляються.

### Числа обрізалися в полях

- Числові поля мають достатню ширину; на вузькому екрані розгорніть вікно або оновіть
  клієнт.

### Android: автозапуск після перезавантаження

- Андроїд скидає USB-дозвіл після ребута. Сервер стартує в емуляторі й сам перемикається
  на USB після розблокування. Увімкніть «Автопідтвердження USB» (спеціальні можливості;
  для Android 13+ спершу «Дозволити обмежені налаштування»), «Дозволити фон» і
  автозапуск у прошивці (OnePlus/Xiaomi).

### Андроїд: звук зникає у фоні

- Дозвольте роботу без обмежень батареї: Налаштування → Застосунки → SDR Scan → Батарея
  → «Без обмежень».

### Оновлення

Повний розбір — на сторінці [Оновлення та перевстановлення](Updates). Коротко:

- Кнопка **⟳ Оновлення** перевіряє GitHub Releases і відкриває діалог вибору:
  **Клієнт** або **Сервер**, канал **Стабільний реліз** або **Бета (пререліз)**.
  Без інтернету показується повідомлення про помилку перевірки.
- Якщо останній реліз каналу **новіший** — кнопка **«Оновити»**; якщо **збігається**
  зі встановленою версією — кнопка **«Перевстановити»** (ставить ту саму версію поверх
  поточної, конфігурація й записи зберігаються). Якщо реліз старіший або без потрібного
  файлу — дія неактивна з поясненням у «Деталях».
- Оновлення клієнта: Windows — тихий інсталятор з одним UAC; Linux Qt — розпакування
  релізного tar.gz і перезапуск. Якщо клієнт запущено з вихідного коду, автоматичне
  оновлення недоступне — є кнопка «Сторінка релізу».
- Оновлення сервера запускається з клієнта по HTTP (`POST /api/update/start`) і
  виконується сервером у фоновому режимі; після перезапуску сервера клієнт автоматично
  перепідключається. Серверам без `/api/update/*` (старіші за `0.2.6b`) і Android-серверу
  віддалене оновлення недоступне (пункт «Сервер» вимкнено); Python- і Rust-сервери
  `0.2.6b+` підтримують оновлення й перевстановлення однаково.
