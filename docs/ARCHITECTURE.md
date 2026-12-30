# Архітектура SDR Scan 0.2.6c

## Компоненти

```
┌─────────────────────────── СЕРВЕР (ПК / Raspberry Pi / Android) ───────────────────────────┐
│                                                                                            │
│  librtlsdr / API / libusb / libhackrf ──IQ──► tuners/rtlsdr.py + rtltcp.py (DSP) ──PCM16──► ScanEngine ──► WavWriter ──► data/
│  (або mock, JNI, legacy rtl_tcp)              демодуляція numpy                          │   │   ▲        (WAV + SQLite) │
│                                                                                          │   │   └── pre-roll 2 с        │
│                                                                                          │   └── noise floor, squelch, hang │
│                                                 ▼                                          │
│                                            Hub (WebSocket)  ◄── REST /api/*                 │
│                                                 │                                          │
│                            IQ-запис і аналіз IQ (iq.py)  ──►  data/iq_recordings/           │
└─────────────────────────────────────────────────┬──────────────────────────────────────────┘
                                                  │  JSON + бінарні аудіокадри
                              ┌───────────────────┼───────────────────┐
                              ▼                   ▼                   ▼
                     Android (Kotlin)      Windows (C#/WPF)      Linux (PySide6/Qt 6)
                     foreground service    NAudio, аналіз        QtMultimedia, аналіз
                     локальний WAV         локальний WAV          локальний WAV
```

Ключове рішення: **сканування виконує сервер**, бо донгл фізично один і сирий IQ по
мобільній мережі не передаси. Клієнт керує сервером (профіль, смуги, старт/стоп, ручна
частота, запис, IQ) і отримує вже демодульоване аудіо PCM16 16 кГц моно (32 КБ/с).
У режимі `auto` сервер може об'єднувати кілька SDR в один віртуальний широкосмуговий
приймач (`tuners/multi.py`): демодуляцію/сканування веде приймач, що покриває VFO, а
решта приймачів наповнює спільну зшиту панораму.

## Модулі сервера (`server/core/app`)

| Файл | Відповідальність |
|---|---|
| `config.py` | шляхи, порти, бекенд, retention, `bandwidth_by_mode`, `iq_recordings_dir`, збереження налаштувань |
| `models.py` | Pydantic-моделі профілю (`ScanProfile`, `ScanEntry`) і записів (`RecordingInfo`) |
| `tuners/base.py` | інтерфейс `SdrDevice`, типові смуги, `AudioChunk`, спектральні константи |
| `tuners/rtlsdr.py` | прямий RTL-SDR через `librtlsdr` (ctypes/libloading, async callback → cu8 IQ); використовує DSP-конвеєр `RtltcpDevice`, без `rtl_tcp.exe` |
| `tuners/rtltcp.py` | DSP-конвеєр cu8 IQ (демодуляція FM/AM/SSB на numpy, спектр, VFO-зсув, `drain`) і legacy/віддалений протокол `rtl_tcp` |
| `tuners/mock.py` | синтетичний сигнал для розробки й перевірки без донгла |
| `tuners/sdrplay.py` | native SDRplay API 3.x backend (RSP1/1A/1B/2/duo/dx/dxR2; Windows `sdrplay_api.dll`, Linux `libsdrplay_api.so`), перелік RSP через API |
| `tuners/discovery.py` | режим `auto`: пошук RTL-SDR напряму через `librtlsdr` (фолбек `rtl_tcp`, якщо бібліотека недоступна), пошук SDRplay/Fobos/HackRF, вибір single/multi; `AutoDiscovery` кожні 2 с додає нові приймачі в працюючий `MultiDevice` |
| `tuners/multi.py` | `MultiDevice`: планування ділянок приймачів, фонові pump-задачі, перемикання активного приймача за VFO, зшивання PSD з перекриттям і вирівнюванням рівня |
| `scan.py` | планування, очищення IQ, вимірювання, squelch, фільтр шуму, утримання, запис, ручний прийом, IQ-запис; активність сканера (`scan_tile`, `active_channels`), `band_search`-плитки |
| `wideband.py` | багатоканальний широкосмуговий сканер: плитки (`tile_width_for`/`wideband_tile_percent`), піковий пошук по відображуваній панорамі (`spectrum_channel_scores`, `band_search_peaks` з уточненням частоти по IQ), віртуальні VFO на спільному IQ-потоці, запис кандидатів, `spectral_snr` |
| `decoder.py` | інтеграція DSD-FME (цифровий голос і транкинг) |
| `iq.py` | читання/запис IQ (cu8/cs16/cf32/wav), спектр, водоспад, демодуляція, скан IQ-файлів |
| `recorder.py` | потоковий WAV-писач PCM16 16 кГц |
| `storage.py` | SQLite-метадані, файли WAV, purge за retention |
| `hub.py` | WebSocket-клієнти, черги `asyncio.Queue`, розсилка JSON/аудіо |
| `main.py` | FastAPI: REST `/api/*`, WebSocket `/ws`, запуск/зупинка сервісів |

Android-сервер використовує копію цього ж Python-ядра (`server/android-app/app/src/main/python/app`)
і додає Kotlin-обгортку для USB/`librtlsdr` (локальні потоки, сумісні з `rtl_tcp`), foreground service та автозапуску.

### Rust-сервер (`rust-server/`)

Автономний порт серверного ядра на Rust (crate `sdrscan-server`, бінарник
`sdrscan-server.exe` у Windows / `sdrscan-server` у Linux), сумісний із тим самим
REST/WebSocket-протоколом, `config.json`, `profile.json` і `state.json`. Реалізує ті самі
бекенди (`mock`, прямий `librtlsdr`, legacy `rtl_tcp`, Fobos через libusb, HackRF, SDRplay 3.x),
wideband-сканер (`wideband_tile_percent`, `band_search`, піковий режим) і ті самі поля стану
(`scan_tile`, `active_channels`). Швидший за Python-ядро (DSP на AVX2 + кеш FFT-планів,
менше RAM); Rust-ядро типове для Windows/Linux-сервера, а Python-ядро лишається спільним для Android (Chaquopy).

Збірка: `cargo build --release --locked --manifest-path rust-server/Cargo.toml`.
Windows-інсталятор кладе поруч обидва ядра — `sdrscan-server-rust.exe` (Rust, типово) і
`sdrscan-server.exe` (Python); у вікні сервера на вкладці «Налаштування» є галочка
**«Ядро сервера: Rust»** (`server_engine: "rust"` у `config.json`, типово), а окремий ярлик
«SDR Scan Server (Rust, console)» запускає Rust-ядро напряму. Офіційні Linux-пакети
(збірка CI) додають `sdrscan-server-rust` і `linux/run-rust.sh`; локальна збірка
`tools/make_linux_packages.py` включає Rust-бінарник, якщо покласти його в
`dist/linux/rust/sdrscan-server-rust`. Rust-сервер не використовується в Android-APK.

## Алгоритм сканування

Стан: `idle → scanning → recording → scanning`; ручний режим — `listening`.

1. **План.** Профіль розгортається у список частот (обмеження 20 000 точок за прохід).
   Для діапазону ефективний крок:
   `step_eff = max(1000, min(entry.step, bandwidth(entry.mode) // 2))`.
   `bandwidth(mode)` береться з `bandwidth_by_mode`, інакше —
   `DEFAULT_BANDWIDTHS[mode]`. Це гарантує перекриття сусідніх каналів.
2. **Перестройка.** `tune(freq, mode)`, пауза `settle_ms` (типово 60 мс).
3. **Очищення IQ.** `drain` (rtl_tcp) зливає залишки потоку попередньої частоти
   (quiet=0.015, budget=0.08); для пристроїв без `drain` відкидається один блок.
4. **Вимір.** Читаються мінімум два блоки (не менше `measure_ms`, типово 80 мс);
   збирається пік RSSI, оцінка шумової дорожки та кількість блоків-кандидатів.
5. **Поріг.** `snr = peak - noise_floor >= squelch_db`; додатково перевіряється
   частка сигнальних блоків і фільтр шуму (спектральна пласкість).
6. **Підтвердження.** Наступний блок перевіряє сигнал; якщо він зник — сервер не йде
   одразу, а лишається на частоті на `hang_ms` (див. п. 9).
7. **Запис.** Пишеться pre-roll (до 30 блоків ≈ 2–3 с), потім потік у WAV і клієнтам.
8. **Активність.** Запис триває, поки сигнал вище порогу; `last_active` оновлюється,
   коли поточний блок — сигнал і частка активних блоків у вікні достатня.
9. **Утримання (`hang_ms`).** Після зникнення сигналу сервер лишається на частоті до
   `hang_ms` з моменту останнього активного блоку й продовжує читати/класифікувати
   потік. Якщо сигнал повертається — запис поновлюється (або починається, якщо його ще
   не було). Це стосується і втрати сигналу до підтвердження, і відмови кандидата.
10. **Завершення.** `duration_ms < min_signal_ms` → файл видаляється, клієнтам
    `signal_discard`. Інакше `storage.add(info)` і `signal_end`. Стеля тривалості —
    `profile.max_record_seconds` (0 → `config.MAX_RECORD_SECONDS`, типово 300 с).

Ручний режим (`tune`, `_listen`) стрімить аудіо без запису; ручний запис
(`set_manual_record`) пише WAV незалежно від порогу й фільтра шуму, доки не буде
вимкнений або не досягне стелі.

## Профіль і смуги

- `ScanProfile.entries`: `kind` (`freq`/`range`), `freq`/`start`/`end`, `step` (Гц),
  `mode`, `name`, `enabled`.
- Порогові поля профілю: `squelch_db`, `min_signal_ms`, `hang_ms`, `settle_ms`,
  `measure_ms`, `max_record_seconds`.
- Смуги: `config.bandwidth_by_mode` — словник `mode -> Hz`. `set_bandwidth(hz, mode)`
  зберігає значення для режиму й змінює активний фільтр/`bandwidth_hz` лише тоді, коли
  `mode` збігається з `current_mode`. Перед кожним каналом `_channel` викликає
  `_apply_mode_bandwidth(mode)`, тому демодулятор завжди має смугу свого режиму.

## IQ-записи й аналіз

- `iq.IqRecorder` пише сирий IQ-потік (`chunk.iq_cu8`) у файл і метадані (частота
  центру, VFO-зсув, режим, смуга, FFT, усереднення, flatten, тривалість).
- Тека зберігання — `config.IQ_RECORDINGS_DIR` (`iq_recordings_dir` або
  `data/iq_recordings`).
- `iq.py` надає читання/запис cu8/cs16/cf32/wav, розрахунок спектра/водоспаду,
  демодуляцію AM/NFM/WFM/USB/LSB і скан сигналів у файлі.
- REST-маршрути `/api/iq/*` керують живим записом, списком/видаленням IQ-файлів, текою
  IQ і аналізом завантажених IQ. Windows-клієнт має власну реалізацію офлайн-аналізу
  (`LocalIq.cs`, `MainWindow.Iq.cs`), тому відкриває локальні IQ/WAV і без сервера.

## Чому запис не втрачається

Сервер пише **завжди**, навіть коли клієнтів нуль (shadow-режим). Клієнт, поки онлайн,
пише власну копію. Після підключення синхронізація питає список записів, довантажує
відсутні через REST (з `Range` для докачки) і за бажанням видаляє серверну копію.
Ключ ідемпотентності — `id` запису, тому повторна синхронізація нічого не дублює.
Сервер зберігає записи лише `retention_hours` (типово 72 год).

## Зберігання

```
data/
├─ sdrscan.sqlite3          метадані записів
├─ profile.json             поточний профіль
├─ last_tune.json           остання ручна частота/VFO/режим
├─ audio/YYYY/MM/DD/        WAV 16 кГц, моно, PCM16
└─ iq_recordings/           IQ-записи (або тека з iq_recordings_dir)
```

Ім'я WAV: дата, час, назва точки профілю (або частота) у MHz. Розмір WAV — 32 КБ/с
(≈115 МБ/год безперервного запису).

## Багатоклієнтність

`Hub` тримає для кожного клієнта `asyncio.Queue(maxsize=256)` і окрему задачу-відправник.
Повільний клієнт не блокує сканер: застарілі кадри для нього відкидаються. Порядок
«JSON-метадані → бінарний PCM» зберігається, бо обидва елементи йдуть через одну чергу.
Стан сканера (`state`) періодично розсилається всім клієнтам; профіль і налаштування
спільні.

## Платформна стратегія

- **Серверне ядро** — спільний Python-код; папки ОС містять інсталятори, запускалки,
  systemd, Android-обгортку й нативні бібліотеки.
- **SDR-доступ** — RTL-SDR напряму через `librtlsdr` (`librtlsdr.dll` на Windows,
  `librtlsdr.so` на Linux; на Android — JNI `librtlsdr` із локальними потоками,
  сумісними з `rtl_tcp`), native SDRplay API 3.x (Windows/Linux; RSP1/RSP1A/RSP1B/RSP2/
  RSPduo/RSPdx/RSPdxR2), Fobos SDR через libusb, HackRF One через libhackrf, `mock`;
  legacy `rtl_tcp` — лише явний бекенд `rtltcp` (віддалений) або фолбек, якщо
  `librtlsdr` недоступна. Windows/Linux у режимі `auto` самі відкривають RTL-SDR напряму
  й зшивають кілька приймачів (RTL-SDR і/або SDRplay) в одну панораму.
- **Windows-інсталятор сервера** містить офіційний `SDRplay_RSP_API-Windows-3.15.exe`
  і виконує його приховано (задача «SDRplay API 3.15 + RSP driver»): служба
  `SDRplayAPIService`, `sdrplay_api.dll` та підписані драйвери RSP; WinUSB через
  Zadig потрібен лише для RTL-SDR.
- **Клієнти нативні під кожну ОС:** Windows — C#/WPF (.NET 8) + NAudio; Linux — Python +
  PySide6 / Qt 6 Widgets + QtMultimedia (GTK4 + GStreamer — запасний); Android —
  Kotlin/Compose + AudioTrack + foreground service.
- **Спільний контракт** — REST/WebSocket (`docs/PROTOCOL.md`).

## Безпека

Автентифікації й шифрування немає: сервер слухає `0.0.0.0:47391` і призначений для
довіреної локальної мережі. Для віддаленого доступу використовуйте VPN.

## Документація

- `docs/wiki/` — повна вікі українською (Markdown, переглядається на GitHub).
- `docs/help/src/` — офлайн-довідка (HTML → PDF/CHM у дистрибутиві).
- `docs/PROTOCOL.md` — протокол REST/WebSocket.
- `docs/ARCHITECTURE.md` — цей документ.
