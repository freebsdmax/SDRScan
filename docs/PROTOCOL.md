# Протокол

Сервер віддає два інтерфейси:

- **REST** (`/api/*`) — метадані, профіль, список записів, завантаження WAV.
- **WebSocket** (`/ws`) — керування, стан у реальному часі, аудіопотік.

Усі JSON-поля — `snake_case`. Аудіо — PCM16, 16000 Гц, моно, little-endian.

## WebSocket

### Підключення

```
ws://<host>:<port>/ws
```

Одразу після `accept` сервер надсилає `hello`:

```json
{
  "type": "hello",
  "server": "sdrscan",
  "version": "0.2.6f",
  "device": {
    "id": "multi", "name": "2 SDR: RTL-SDR (librtlsdr) + SDRplay RSP 0000000001",
    "driver": "multi", "min_freq": 24000000, "max_freq": 1766000000,
    "sample_rate": 3780000, "tuner": "R820T + SDRplay RSP",
    "max_sample_rate": 3780000, "gain_db": 15.0
  },
  "devices": [
    {"id": "rtlsdr0", "driver": "rtlsdr", "role": "active", "connected": true, "center_hz": 145600000, "span_hz": 2400000},
    {"id": "sdrplay-0000000001", "driver": "sdrplay", "role": "panorama", "connected": true, "center_hz": 145200000}
  ],
  "profile": {
    "name": "demo",
    "entries": [
      {"kind": "freq", "freq": 145500000, "mode": "nfm", "name": "VHF call", "enabled": true, "step": 12500, "band_search": false},
      {"kind": "range", "start": 433050000, "end": 433550000, "step": 25000,
       "mode": "nfm", "name": "PMR446", "enabled": true}
    ],
    "squelch_db": 6.0, "min_signal_ms": 400, "hang_ms": 1200,
    "settle_ms": 60, "measure_ms": 80
  },
  "state": {
    "sdr": "rtl0", "state": "scanning", "freq": 145500000, "mode": "nfm",
    "rssi": -73.4, "snr": 9.2, "noise_floor": -82.6, "profile": "demo"
  },
  "recordings_total": 42
}
```

### Клієнт → сервер

| `type` | Поля | Дія |
|---|---|---|
| `hello` | `client_id` (необов'язково) | рукостискання, сервер ігнорує |
| `start` | — | почати сканування |
| `stop` | — | зупинити сканування |
| `tune` | `freq` (Гц), `mode` | ручне налаштування, стан `listening` |
| `mode` | `mode` (`nfm`/`wfm`/`am`/`usb`/`lsb`/цифрові) | змінити модуляцію на льоту без зміни частоти й зсуву VFO; перезапускає демодулятор із новим режимом |
| `device_config` | `id` (id приймача), `role` (`both`/`spectrum`/`scan`, необов'язково), `sample_rate` (Гц, необов'язково), `bias_tee` (bool), `baseband_filter_hz` (Гц або `null` = авто), `antenna` (`TX/RX`/`RX2`), `ppm` (-1000…1000), `offset_tuning` (bool), `direct_sampling` (0/1/2), `digital_agc` (bool) | у мульти-SDR: роль приймача (`spectrum` — панорама й ручне прослуховування, `scan` — сканер частот, `both` — універсальний) та/або індивідуальна смуга IQ (Fs) для цього приймача; зберігається у `config.json` (`device_roles`, `device_rates`) |
| `profile` | `profile` (об'єкт) | замінити профіль і зберегти на диск |
| `status` | — | попросити поточний стан |
| `spectrum_subscribe` | `on` (`true`/`false`) | індивідуально для цього WebSocket-клієнта: пауза/відновлення потоку кадрів `spectrum` (напр. коли вкладка «Спектр» неактивна); типово `true` для сумісності зі старими клієнтами |
| `spectrum_config` | `fft` (128…4096, степінь 2), `avg` (1…8 — усереднення кадрів), `flatten` (`true`/`false` — вирівнювання шумової доріжки), `fps` (`"auto"` або `"5"`/`"10"`/`"12"`/`"15"`/`"20"`/`"30"` — стабільні пресети кадрів/с водоспаду), `window` (`"blackman-harris-4"`/`"blackman-harris-7"`/`"blackman"`/`"hamming"`/`"hann"`/`"none"` — вікно канального FIR-фільтра), `order` (0 = авто: WFM 250, інші 1000; або 32…4096), `audio` (`true`/`false` — ФНЧ аудіо після демодулятора) | обробка RF-панорами, темп водоспаду й фільтри каналу; налаштування зберігаються на сервері (`config.json`: `spectrum_fps`, `channel_filter_window`, `channel_filter_order`, `filter_audio`) і спільні для всіх клієнтів |
| `bandwidth` | `hz` (500…250000), `mode` (необов'язково, типово поточний режим) | ширина каналу демодулятора (ФНЧ на IQ); без вибору клієнта діють типові значення: nfm 12500, am 9000, usb/lsb 3000, wfm 200000, p25/dmr/nxdn96 12500, nxdn 8000; значення запам'ятовується за режимом і зберігається на сервері |
| `sample_rate` | `hz` (240000…`max_sample_rate`) | частота дискретизації донгла = ширина панорами водоспаду (напр. 2400000 → ±1.2 МГц); для одиночного SDRplay — 2 000 000…3 200 000; демодулятор при цьому працює на 240 кГц після поліфазної децимації; зберігається на сервері й відновлюється після перезапуску. У мульти-SDR режимі (`driver: "multi"`) `sample_rate` — сумарна ширина зшитої панорами; `config.json` зберігає частку кожного приймача |
| `multi_overlap` | `percent` (0…50) | У мульти-SDR режимі з 2+ приймачами: частка перекриття двох внутрішніх ділянок у відсотках; панорама й активний приймач переналаштовуються одразу, значення зберігається в `config.json` (`multi_overlap_percent`) |
| `noise_gate` | `on` (`true`/`false`) | увімкнути/вимкнути спектральний фільтр шуму сканера; зберігається в `config.json` |
| `wideband_config` | `channels` (`0…32`, також `wideband_scan_channels`), `dwell_ms` (`50…10000`, `wideband_scan_dwell_ms`), `tile_percent` (`0` або `5…100`, `wideband_tile_percent`; кома як десятковий роздільник дозволена), `nearest_peak` (`true`/`false`, також `wideband_nearest_peak`) | налаштування широкосмугового сканера на льоту: ліміт одночасних каналів, пауза очікування, ширина плитки у % від поточної смуги приймача (`0` = авто `min(span·0.84, 16.8 МГц)`, `5…100` = `span·pct/100`; значення <5 нормалізуються в `0`; поза `0…100` — запит відхиляється). `nearest_peak: true` — із точок профілю, що бачать один видимий пік, брати найближчу до центру піка (менше пропусків слабких станцій біля краю біна); `false` (типово) — попередня поведінка з найнижчою частотою плато. Зберігається в `config.json`; після зміни сканер переплановує плитки |
| `offset` | `hz` (в межах ±0.47·`sample_rate`) | зсув програмного VFO відносно апаратного центру (LO) — перестройка кліком по водоспаду без зсуву панорами; `tune` скидає зсув у 0. У мульти-SDR режимі LO — спільний віртуальний центр, а VFO обслуговує приймач, чия ділянка його покриває |
| `gain` | `db` (0…50 або `"auto"`/`null`) | RF gain донгла (RTL-SDR напряму через `librtlsdr`: `rtlsdr_set_tuner_gain_mode`/`rtlsdr_set_tuner_gain`, крок 0.1 дБ; legacy `rtl_tcp` — `SET_GAIN_MODE`/`SET_GAIN`; SDRplay — `auto`=AGC із setpoint −35 dBFS, 0…50 дБ → gain reduction 59…20 дБ); сервер оновлює `device.gain_db` у стані й зберігає значення в `config.json` (`rtl_gain`). У режимі `auto` мульти-SDR сервер додатково вирівнює рівні всіх ділянок панорами за виміряним шумовим порогом (`noise_floor_db`/`level_offset_db`); те саме вирівнювання діє і в `manual`, щоб різні апаратні шкали не давали білих/чорних смуг |

Приклад:

```json
{"type": "profile", "profile": {"name": "default", "entries": [...],
 "squelch_db": 6, "min_signal_ms": 400, "hang_ms": 1200,
 "settle_ms": 60, "measure_ms": 80}}
```

`entries[].band_search` (типово `false`, лише для `kind: "freq"`): повносмуговий пошук. Сервер ставить LO на `freq` запису, спостерігає весь діапазон приймача `±span/2` (не обмежений `wideband_tile_percent`), знаходить на **відображуваній панорамі** (`spectrum`-кадр, ті самі байти, що бачить водоспад) локальні піки з висотою `≥ squelch_db` над 0 дБ шумовою базою (DC ±2 біни й краї ігноруються) і записує будь-який знайдений сигнал на його реальній частоті, уточненій по сирому IQ (`freq` запису = знайдена частота, `mode`/`name` — з запису профілю). `spectral_snr` такого кандидата дорівнює видимій висоті піка в дБ. Для `kind: "range"` прапорець ігнорується й завжди зберігається як `false`. Емулятор `mock` також є широкосмуговим джерелом: для сканера він віддає IQ і панораму на всій вибраній смузі до 50 МГц, тому `band_search` на `mock` працює по всьому діапазону `freq ± span/2`.

### Сервер → клієнт

| `type` | Поля | Коли |
|---|---|---|
| `hello` | див. вище | після підключення |
| `state` | `sdr`, `state`, `freq`, `mode`, `rssi`, `snr`, `noise_floor`, `profile`, `decoder`, `fft`, `bandwidth_hz`, `bandwidth_by_mode`, `sample_rate`, `spectrum_avg`, `spectrum_flatten`, `spectrum_fps`, `channel_filter_window`, `channel_filter_order`, `filter_audio`, `squelch_db`, `noise_gate`, `wideband_scan_channels`, `wideband_scan_dwell_ms`, `wideband_peak_scan`, `wideband_peak_observe_ms`, `wideband_tile_percent`, `wideband_nearest_peak`, `wideband_tile_hz`, `scan_tile`, `active_channels`; у мульти-SDR — `devices`, `multi`, `connected_devices`, `multi_overlap_percent`, `span_choices` (`[{percent, span_hz}]`), `panorama_slices` (`[{id, name, driver, center_hz, span_hz, lo_hz, hi_hz, noise_floor_db, level_offset_db}]` — який приймач яку ділянку зшитої панорами покриває, у координатах повної сумарної смуги без обрізання нерівних приймачів; `noise_floor_db` — виміряний рівень шуму ділянки, `level_offset_db` — поправка рівня, увімкнена в `auto` RF gain) | кожні ~0.5 с під час сканування, а також одразу (не частіше ~150 мс) при зміні складу `active_channels`. `mode` може бути `nfm`, `wfm`, `am`, `usb`, `lsb`, `p25`, `dmr`, `nxdn`, `nxdn96`. `decoder` для цифрових режимів: `available`, `running`, `mode`, `trunking`, `sync`, `tg`, `src`, `nac`, `ran`, `cc`, `slot`. `bandwidth_hz` — ефективна смуга поточного режиму, `bandwidth_by_mode` — збережені смуги за режимами. `devices` — список приймачів із ролями (`active`/`panorama`) |
| `profile` | `profile` | після застосування профілю |
| `signal_start` | `recording` | сигнал пробив squelch, запис почався |
| `audio` | `rec_id`, `seq`, `sr`, `rssi` | перед кожним бінарним кадром |
| `spectrum` | `freq` (центр LO), `tuned` (частота VFO), `offset` (Гц від LO), `mode`, `sr` (смуга, Гц; у мульти-SDR — сумарна ширина зшитої панорами), `bins`, `lo`, `hi` (дБ відносно шуму, типово −10…+30), `squelch_db`, `data` (base64) | RF-панорама навколо апаратного центру донгла (у мульти-SDR — зшита з кількох приймачів навколо спільного центру) під час ручного прослуховування або запису сигналу (~15 кадрів/с у `auto`; темп можна вибрати в «ВИГЛЯД → Кадри/с»: 5/10/12/15/20/30, або задати через `spectrum_config.fps`). Шкала **відносна**: 0 дБ = оцінена середня щільність шуму; сигнал, що заповнює смугу каналу з SNR S дБ, піднімає свої біни приблизно на S дБ, тому поріг сканування `squelch_db` відповідає лінії на панорамі. VFO може бути зміщений у межах смуги (`offset`), панорама при цьому не зсувається |
| `signal_end` | `recording` | запис завершено, файл збережено |
| `signal_discard` | `rec_id` | сигнал коротший за `min_signal_ms`, файл видалено |
| `warn` | `message` | некритична проблема |
| `error` | `message` | помилка (наприклад, втрачено SDR) |

`scan_tile` — поточна плитка/прохід сканування (об'єкт або `null`):
`{"center_hz": 109000000, "span_hz": 50000000.0, "low_hz": 88000000.0, "high_hz": 130000000.0, "band_search": false, "entry_freq": null, "name": null, "mode": "wfm"}`.
`low_hz..high_hz` — смуга, яку реально сканує плитка: для звичайної широкосмугової плитки це **мінімальна..максимальна частота точок профілю в цій плитці** (не все апаратне вікно `wideband_tile_hz`: наприклад, профіль 88–118 МГц показує `88.0–118.0 МГц`, навіть якщо плитка 45 МГц); `wideband_tile_percent` визначає, як профіль групується в плитки — при зменшенні відсотка профіль ділиться на більше дрібних плиток із вужчими смугами `low_hz..high_hz`. Для `band_search` — уся смуга приймача `center ± span_hz/2` (`center` = `freq` запису, `entry_freq` = налаштована частота, `name`/`mode` — з запису профілю), для одиночного каналу (`channel`) — `freq ± bandwidth(mode)/2`. `span_hz` — завжди `sample_rate` приймача (вісь водоспаду).

`active_channels` — масив каналів, що зараз перевіряються (`state: "candidate"`) або пишуться (`state: "recording"`, `signal_start` уже надіслано):
`{"freq": 109012500, "mode": "wfm", "name": null, "state": "candidate", "snr": 5.6, "spectral_snr": 12.1, "band_search": false, "kind": "profile"}`.
Додаткові діагностичні поля кандидата: `gate_kind` (`voice`/`tone`/`noise`/`silence` — останній вердикт voice-gate), `signal_ms` / `eval_ms` (накопичене «сигнальне» й оцінене аудіо кандидата в мс), `share_pct` (їх частка у відсотках), `reject_reason` (`low_snr` / `no_voice_share` / `low_voice_share` / `timeout`, лише для відхиленого кандидата). Причини відмов також пишуться в лог ядра (`agent-core.log`).

`kind = "profile"` — точка профілю, `kind = "peak"` — знайдений `band_search` пік (`freq` = реальна частота піка, `band_search: true`). Сортування за `freq`; `snr` — демодульований SNR блока (оновлюється на кожному IQ-блоці, `null` якщо немає); `spectral_snr` — спектральний SNR вибору (для пікового режиму й `band_search` це **видима висота піка на відображуваній панорамі** в дБ над 0 дБ шумовою базою, узгоджена з лінією порогу; `null` для legacy non-peak каналів). Кандидат потрапляє в `active_channels` лише після першого демодульованого блока (записи — завжди). Поріг `squelch_db` перечитується на кожному проході: при підвищенні порога кандидати з `spectral_snr < squelch_db` одразу скасовуються (тимчасовий кліп видаляється, без `signal_start`/`signal_end`), активні записи не чіпаються. У обмеженій за часом плитці стоянку продовжує лише підтверджений запис до `max_record_seconds`; кандидати плитку не тримають і скасовуються при вичерпанні часу. Коли сканер не сканує (idle, listening, stop, error, перепланування), сервер надсилає `scan_tile: null`, `active_channels: []`. `wideband_tile_percent` — збережений відсоток ширини плитки (`0` = авто), `wideband_nearest_peak` — вибір частоти кандидата найближче до центру видимого піка (`false` = найнижча частота плато), `wideband_tile_hz` — розрахована ширина плитки для поточної `sample_rate`. Поведінка однакова в Python-ядрі та Rust-сервері.

`mode`: для `p25`, `dmr`, `nxdn`, `nxdn96` сервер демодулює IQ у 48 кГц дискримінаторне аудіо, декодує його через DSD-FME і віддає клієнтам декодований голос 16 кГц (той самий формат `audio`). Під час ручного прийому (`listening`) сервер підключає RIGCTL-міст: DSD-FME у режимі транкингу може переводити VFO на голосові канали; `state.freq` тоді показує поточну частоту VFO, а `state.decoder.trunking = true`.

`recording`:

```json
{
  "id": "66b28ee36e214ec6",
  "sdr": "rtl0",
  "freq": 433100000,
  "mode": "nfm",
  "name": "PMR446",
  "started_at": "2026-12-13T08:22:41.427000Z",
  "ended_at": "2026-12-13T08:22:46.167000Z",
  "duration_ms": 4400,
  "peak_snr": 14.6,
  "rssi": -51.5,
  "codec": "pcm_s16le",
  "sample_rate": 16000,
  "channels": 1,
  "size_bytes": 140844,
  "wideband": false
}
```

`wideband: true` позначає запис каналу багатоканального («широкосмугового») сканера: сервер сам пише WAV і не транслює для нього окремий потік `audio`, а клієнти не створюють локальне дзеркало такого запису. Кілька каналів можуть одночасно надсилати `signal_start` / `signal_end` з однаковою смугою приймача.

### Аудіокадри

Правило просте: **спочатку JSON `audio`, одразу за ним один бінарний кадр**.

```json
{"type": "audio", "rec_id": "66b28ee36e214ec6", "seq": 17, "sr": 16000, "rssi": -51.2}
```

Далі йде `ArrayBuffer`/`ByteString` з PCM16. Обидва повідомлення йдуть в
одній черзі WebSocket, тому порядок гарантований. Клієнт запам'ятовує
`rec_id` з JSON і застосовує його до наступного бінарного кадру.

Для ручного прослуховування `rec_id` дорівнює `"live"` — ці кадри не
потрапляють у файл, лише в динамік.

Розмір кадру залежить від бекенда: `mock` — 100 мс, `rtlsdr`/`rtltcp` — ~68 мс.

## REST

Базовий URL — `http://<host>:<port>`. Порт за замовчуванням — `47391`
(`server/config.json`). У нативних клієнтах host і port вводяться окремими
полями, `http://` писати не потрібно.

### `GET /api/health`

```json
{"ok": true, "version": "0.2.6f", "uptime_s": 120, "backend": "multi",
 "device": {...}, "devices": [...], "clients": 2, "recordings": 42, "engine": "scanning"}
```

`backend` — `multi` (2+ приймачі), `rtlsdr` (напряму через librtlsdr), `rtltcp` (legacy/віддалений), `sdrplay`, `fobos`, `hackrf`, `b200`, `mock`; `devices` — список
приймачів (у `auto` це всі знайдені RTL-SDR і SDRplay RSP).

### `GET /api/system`

Моніторинг хоста й процесів (без авторизації, як і `/api/health`; є і в
Python-сервері, і в Rust-сервері, і в Android-дзеркалі):

```json
{"ts": 1766000000000, "hostname": "PC", "os": "windows", "cpu_count": 8,
 "cpu_percent": 12.5, "mem_total": 16988999680, "mem_used": 12634759168,
 "mem_percent": 74.4, "net_rx_mbps": 0.21, "net_tx_mbps": 1.4,
 "disk_read_mbps": 0.02, "disk_write_mbps": 0.16,
 "processes": [{"pid": 1234, "name": "sdrscan-server.exe", "cpu_percent": 3.1,
   "mem_bytes": 85000000, "mem_percent": 0.5, "disk_read_mbps": 0.0,
   "disk_write_mbps": 0.0, "net_rx_mbps": 0.01, "net_tx_mbps": 0.8}]}
```

`os` — `windows`, `linux` або `android`. `cpu_percent` процесу нормалізовано на
всю машину (100 = зайняті всі ядра). `disk_*_mbps` — МБ/с (10^6 байт/с),
`net_*_mbps` — Мбіт/с. `net_*_mbps` процесу заповнюється лише для власного pid
сервера (Python рахує WebSocket-кадри й тіла HTTP, Rust — WebSocket-кадри), для
інших процесів — `null`. Перший
виклик робить базовий зріз і чекає ~0.2 с, тому відповідь одразу містить
осмислені швидкості; наступні виклики рахують дельту від попереднього.

### `GET/POST /api/mock/config`, `POST /api/mock/reshuffle`

Керування емулятором SDR (`backend=mock`, Python і Rust ядра):

- `GET /api/mock/config` → `{"ok": true, "settings": {"folder": "...", "stations": 4,
  "modulation": "random", "snr_db": 22.0, "seed": 0, "subdirs": true},
  "status": {...}}`. Усі станції випадково розміщуються в поточній смузі до 50 МГц і
  грають одночасно; коли WAV станції закінчується, вона змінює частоту й бере наступний
  файл, інші станції не змінюються. У аудіо потрапляє лише станція на VFO (з урахуванням
  offset від кліку по водоспаду). `snr_db` задає пік станції відносно локальної шумової
  підлоги; на IQ це та сама SNR у смузі каналу, а рівень демодульованого звуку нормальний
  для voice-gate/фільтра запису. Сканер отримує IQ і панораму на всій вибраній смузі (до
  50 МГц), тому станції знаходяться й записуються по всьому діапазону огляду.
- `POST /api/mock/config` — часткове оновлення тих самих полів; зберігається у `config.json`
  (`mock_folder`, `mock_stations`, `mock_modulation`, `mock_snr_db`, `mock_seed`,
  `mock_subdirs`) і застосовується на живому ядрі без перезапуску.
- `POST /api/mock/reshuffle` — перемішати частоти/файли/режими станцій.

У `record_filter` додано два булеві перемикачі (типово `true`): `trim_lead` — обрізати провідну тишу/статику підтвердженого запису до першого голосового блоку (вимкнення зберігає запис від моменту старту кандидата); `auto_weak` — автоматично пом’якшувати пороги для слабких вузькосмугових AM/NFM/SSB (<14 дБ), коли `weak_enabled=true`.
- `status` містить кількість WAV-файлів і список станцій (`name`, `freq_hz`, `offset_hz`,
  `mode`, `snr_db`).

### `GET /api/status`

Скорочений знімок стану (те саме, що `state` у WebSocket); у мульти-SDR режимі
містить `devices` і `multi: true`.

### Оновлення сервера (`0.2.6a+`)

Тихе самоновлення ядра сервера (реалізовано в Python-сервері, Rust-сервері та
Android-дзеркалі; на Android повертає `can_update: false`, бо APK оновлюється
через систему). Клієнт може оновити віддалений сервер без підключення до машини
сервера:

| Метод | Шлях | Призначення |
|---|---|---|
| GET | `/api/update/check` | перевірити GitHub Releases для каналів `stable` і `beta` |
| POST | `/api/update/start` | запустити фонове оновлення: `{"channel": "stable"\|"beta", "version": "0.2.6f"}` |
| GET | `/api/update/status` | стан/прогрес поточного або останнього оновлення |

`GET /api/update/check`:
```json
{"current": "0.2.6c", "platform": "linux", "asset": "sdrscan-server-linux.tar.gz",
 "can_update": true, "mode": "tarball", "reason": "",
 "channels": {
   "stable": {"channel": "stable", "available": true, "reinstall": false, "version": "0.2.6f",
              "prerelease": false, "page": "https://github.com/...", "notes": "...",
              "asset_name": "sdrscan-server-linux.tar.gz", "download": "https://...",
              "checksum_url": "https://.../SHA256-distrib.txt", "reason": ""},
   "beta": {"channel": "beta", "available": false, "reinstall": true, "version": "0.2.6f", "prerelease": true,
            "reason": "up_to_date", ...}
 }}
```
Канал `stable` бере останній не-пререлізний реліз без літерного суфікса версії;
`beta` — найновіший реліз серед усіх (включно зі стабільними). `reason` порожній,
`up_to_date`, `no_asset` або `no_releases`. Поле `reinstall: true` означає, що
останній реліз каналу збігається з `current` і має потрібний файл — його можна
перевстановити поверх поточної версії (`POST /api/update/start` з тим самим
`version`). `available` і `reinstall` взаємовиключні; якщо реліз старіший за
`current` або файлу немає, обидва `false`. `mode`: `tarball` (Linux) або
`installer` (Windows); `can_update: false` з поясненням у `reason`, якщо сервер
запущено з коду / на Android.

`POST /api/update/start` повертає стан оновлення (або HTTP 409 з `detail`, якщо
оновлення вже виконується / недоступне). Поле `version` може дорівнювати поточній
версії сервера — тоді виконується перевстановлення тієї самої версії поверх поточної
(якщо для каналу `reinstall: true`). Перебіг: `checking → downloading →
verifying → applying → restarting → done` (або `error` з полем `error`). Сервер
завантажує релізний архів, звіряє SHA-256 із `SHA256-distrib.txt` (якщо є),
розпаковує його поверх теки сервера (Linux; `config.json`, `.venv` і дані
зберігаються) або запускає `SDRScan-Server-Setup.exe /VERYSILENT` (Windows) і
перезапускається. Статус зберігається у `update-status.json` поруч зі `state.json`,
тому клієнт бачить `done` навіть після перезапуску процесу. Rust-ядро реалізує ті
самі ендпоінти (завантаження через системні `curl`/`wget`, tar — через `tar`,
Windows-інсталятор — через `ShellExecuteW("runas")`).

### `GET /api/sdrs`

Масив задіяних SDR. У мульти-SDR режимі — по елементу на приймач: поля `SdrInfo`
плюс `role` (`active` або `panorama`), `connected`, `error`, `center_hz`,
`slice_offset_hz`, `span_hz`, `usable_hz`, `psd_age_ms`. Для одиночного SDR —
масив з одного `SdrInfo`.

### `GET /api/profile` / `POST /api/profile`

`GET` повертає поточний профіль, `POST` приймає його ж і зберігає в
`data/profile.json`. `POST` також розсилає `profile` усім WebSocket-клієнтам.

### `GET /api/recordings`

| Параметр | Опис |
|---|---|
| `since_ms` | Unix-час у мс; повернути записи, старші за цей момент |
| `since` | те саме у форматі ISO 8601 (альтернатива `since_ms`) |
| `limit` | максимум записів, за замовчуванням 200, максимум 2000 |

Сортування — від новіших до старіших. Поле `path` у відповідь не входить.

### `GET /api/recordings/{id}`

Метадані одного запису або `404`.

### `GET /api/recordings/{id}/audio`

WAV-файл. Підтримується `Range`:

```
GET /api/recordings/66b2/audio
Range: bytes=0-43

206 Partial Content
Content-Range: bytes 0-43/140844
```

Без `Range` — `200` і повний файл. Це дозволяє докачувати великі записи
після обриву.

### `DELETE /api/recordings/{id}`

Видаляє метадані та файл.

## Синхронізація клієнта

```
1. Клієнт зберігає last_sync_ms (максимальний started_at, який уже має).
2. Після підключення: GET /api/recordings?since_ms=<last_sync_ms>&limit=500
3. Для кожного id, якого немає локально:
       GET /api/recordings/<id>/audio
       зберегти у локальне сховище
4. Якщо у клієнті увімкнено «Видаляти з сервера після синхронізації»:
       DELETE /api/recordings/<id>
   (сервер — буфер; типово опція вимкнена, і копія лишається до retention_hours)
5. last_sync_ms = max(started_at) із відповіді.
6. Повторити, якщо відповідь була повною (limit досягнуто).
```

Ідемпотентність забезпечує `id`: повторне завантаження нічого не дублює.
Клієнт також пише власні записи під час сесії; вони мають той самий `id`,
тому синхронізація їх пропускає.

## Помилки

- Некоректний JSON у WebSocket — ігнорується.
- Невалідний профіль — `{"type": "error", "message": "invalid profile: ..."}`.
- Втрата SDR — стан `error`, спроба перепідключення кожні 3 с.
- HTTP-помилки — стандартні коди (`400`, `404`, `416`).

## Сумісність

Backend сервера (`config.json` → `backend`): `auto` (типово: усі RTL-SDR напряму через
`librtlsdr` — `librtlsdr.dll` на Windows або `librtlsdr.so` на Linux, без допоміжного
`rtl_tcp.exe`; усі SDRplay RSP через API, усі Fobos SDR через libusb і всі HackRF One
через libhackrf; 2+ приймачі — одна широка зшита панорама; якщо пристрій знайдено, але
він зайнятий/недоступний, він лишається в списку як `connected: false` і підключення
повторюється; якщо `librtlsdr` недоступна, `auto` автоматично переходить на legacy
`rtl_tcp`; якщо реальних SDR не знайдено — Python-ядро чекає гарячого підключення, Rust-ядро
переходить на `mock`), `mock` (демо: галочка в GUI), `rtlsdr` (явно один RTL-SDR напряму
через `librtlsdr`), `rtltcp` (явно один зовнішній `rtl_tcp` — legacy/віддалений), `sdrplay`
(явно лише native SDRplay API 3.x: `sdrplay_serial`, `sdrplay_sample_rate` 2.0–3.2 MS/s,
`sdrplay_ppm`), `fobos` (явно Fobos SDR: `fobos_serial`, `fobos_sample_rate`),
`hackrf` (явно HackRF One: `hackrf_serial`, `hackrf_sample_rate` 2–20 MS/s),
`b200` (явно USRP B200mini через in-process UHD-модуль `sdrscan-uhd.dll/.so`: `b200_serial`, `b200_sample_rate` 1–56 MS/s
(можна обмежити `SDRSCAN_B200_MAX_RATE`), `b200_antenna`, `b200_args`,
`b200_wire_format` = `sc16`/`sc12`/`sc8` (або `otw_format=` у `b200_args`);
Python і Rust ядра; у картці пристрою — підсилення RX 0–76 дБ, антена `TX/RX`/`RX2`,
апаратний фільтр `baseband_filter_hz` 0.2–56 МГц або авто, USB-формат IQ (`wire_format`,
типово `sc12`), USB-буфери `num_recv_frames`/`recv_frame_size` (типово Windows 64 / 12280 з WinUSB RAW_IO, Linux/macOS 256 / 16384; UHD приймає `recv_frame_size` до 16360 Б, 16384 зводиться до 16360),
`master_clock_rate` 5–56 МГц або авто, `clock_source`/`time_source` (`internal`/`external`);
у `device_config` відповідні поля). У `auto`:
`rtl_gain` (`auto` або число дБ), `rtl_sample_rate`, `multi_overlap_percent` (0–50, типово
25 — перекриття двох внутрішніх ділянок; менше дає ширшу панораму, але VFO в центрі
ближче до краю смуги); для legacy-фолбеку `rtl_tcp` — `auto_rtl_tcp`, `rtl_tcp_port`
(базовий порт), `rtl_tcp_exe` (шлях або автопошук). Фоновий спостерігач кожні 2 с додає
нові RTL-SDR, SDRplay, Fobos, HackRF і USRP B200-family у працюючу панораму без перезапуску сервера.

Протокол версійований полем `version` у `hello`. Нові поля додаються без
зміни наявних; клієнти мають ігнорувати невідомі `type` та поля.

## IQ API (0.2.4)

Живий запис IQ (cu8) доступний для RTL-SDR (`rtlsdr` / legacy `rtltcp`), SDRplay (`sdrplay`), Fobos (`fobos`), HackRF One (`hackrf`) і USRP B200mini (`b200`). У мульти-SDR можна писати один приймач (`device_id=<id>`) або кілька одночасно (`device_ids=<id1,id2,...>` чи `device_id=all`); список доступних приймачів повертає `GET /api/iq/record/devices`. Без вибору запис стартує лише тоді, коли приймач один; інакше повертається HTTP 400 із проханням вибрати приймач. Кожен приймач пише власний файл сирого IQ (його центр і частота дискретизації), а не зшиту панораму. **Назва файлу містить діапазон частот запису** — `YYYY-MM-DD_HH-MM-SS_<low>-<high>MHz.cu8` (наприклад, `..._92.6622-132.6622MHz.cu8`), у метаданих також є `freq_low_hz`/`freq_high_hz`.

| Метод | Шлях | Опис |
|---|---|---|
| GET | `/api/iq/record/devices` | приймачі, доступні для запису IQ: `{"devices":[{"id","name","driver","sample_rate","center_hz","active"}]}` |
| GET | `/api/iq/record/status` | `active`, `recording` (перший запис), `recordings` (усі активні), `remaining_s` (за наявності), `error` |
| POST | `/api/iq/record/start?seconds=<с>&device_id=<id>` | почати запис сирого IQ (cu8) з одного приймача; також `device_ids=<id1,id2>` або `device_id=all` для одночасного мультизапису кількох приймачів |
| POST | `/api/iq/record/stop` | зупинити й зберегти всі IQ-записи; відповідь: `recording` (перший), `recordings` (усі збережені) |
| GET | `/api/iq/recordings` | список збережених IQ-записів (метадані) |
| GET/POST | `/api/iq/recordings_dir` | отримати/змінити теку IQ (`path`; порожньо — типова) |
| DELETE | `/api/iq/recordings/{id}` | видалити IQ-запис |
| POST | `/api/iq/open` | завантажити IQ-файл у тілі запиту (`name`, `format`, `sample_rate`, `center_freq`) і відкрити сесію аналізу |
| GET | `/api/iq/{id}` | метадані IQ-сесії |
| DELETE | `/api/iq/{id}` | закрити IQ-сесію |
| POST | `/api/iq/recordings/{id}/open` | відкрити збережений IQ-запис як сесію аналізу (аналіз на сервері) |
| GET | `/api/iq/recordings/{id}/file` | завантажити сирий файл IQ-запису на клієнт (явна синхронізація) |
| POST | `/api/iq/recordings/upload` | завантажити локальний IQ-запис на сервер (явна синхронізація; `name`, `id`, `sample_rate`, `center_freq`, `mode`, …) |
| GET | `/api/iq/{id}/spectrum` | спектр IQ-файлу |
| GET | `/api/iq/{id}/waterfall` | водоспад IQ-файлу |
| GET | `/api/iq/{id}/audio` | демодульоване аудіо IQ-файлу (`mode`: `am`, `nfm`, `wfm`, `usb`, `lsb`, `p25`, `dmr`, `nxdn`, `nxdn96`) |
| GET | `/api/iq/{id}/scan` | пошук сигналів у IQ-файлі (`fft`, `threshold_db`) |

Назви полів IQ-метаданих: `id`, `name`, `path`, `file`, `format`, `sample_rate`, `center_freq`, `freq_low_hz`,
`freq_high_hz`, `device_id`, `device_name`, `vfo_offset_hz`, `mode`, `bandwidth_hz`, `fft`, `avg`, `flatten`, `duration_s`,
`size_bytes`, `created_at`.

`bandwidth_by_mode` у `config.json` зберігає смуги за режимами (Гц). `state.gain_max_db` і `devices[].gain_max_db` — повний діапазон RF gain у дБ (для мульти-SDR — менший максимум серед підключених приймачів); `gain` обмежується цим значенням. Повідомлення
WebSocket `bandwidth` з полем `mode` оновлює активний фільтр лише тоді, коли цей режим
збігається з поточним `current_mode`; для інших режимів значення лише запам'ятовується.
`iq_recordings_dir` у `config.json` задає теку IQ-записів.
