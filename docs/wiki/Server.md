# Сервер

Сервер — єдина частина системи, яка фізично працює з RTL-SDR. Він сканує профіль,
демодулює звук, записує WAV та IQ, веде базу записів і віддає клієнтам REST/WebSocket
на порту **47391** (типово).

## Windows

### Встановлення

1. (Для RTL-SDR) Підключіть донгл і встановіть драйвер **WinUSB** через Zadig (меню Пуск →
   SDR Scan Server → Zadig). Виберіть саме RTL-SDR (`RTL2838UHIDIR`, `Bulk-In, Interface 0`).
   Для **SDRplay RSP** Zadig не потрібен: інсталятор сервера встановлює офіційний
   SDRplay API 3.15 і драйвери RSP.
2. Запустіть `Сервер\Windows\SDRScan-Server-Setup.exe`.
3. На кроці мережі залиште **Open TCP port 47391 in Windows Firewall**.
4. Після встановлення: меню Пуск → **SDR Scan Server**
   (`C:\Program Files\SDR Scan Server\SdrScanServerGui.exe`).

### SDRplay RSP (native API, без rtl_tcp)

- Інсталятор містить офіційний `SDRplay_RSP_API-Windows-3.15.exe` і виконує його
  приховано, якщо увімкнено задачу **«SDRplay API 3.15 + RSP driver»** (увімкнена
  типово). Встановлюються служба `SDRplayAPIService`, `sdrplay_api.dll` у
  `C:\Program Files\SDRplay\API\x64` та підписані драйвери RSP1/RSP1A/RSP1B/RSP2/
  RSPduo/RSPdx/RSPdxR2.
- У вікні сервера: вкладка **Налаштування** → галочка **SDRplay RSP (native API)**.
  Вона взаємовиключна з «Режим емулятора (mock)»; поля `rtl_tcp` і автозапуск
  `rtl_tcp` вимикаються. Натисніть **Зберегти налаштування** → **Сервер** → **▶ Запустити**.
- Сервер сам знаходить RSP через API; у журналі з'явиться
  `connected to SDRplay API 3.15: SDRplay RSP ...`.
- Параметри `config.json`: `"backend": "sdrplay"`, `"sdrplay_serial"` (порожньо —
  перший RSP), `"sdrplay_sample_rate"` (2.0–3.2 MS/s, типово 2400000),
  `"sdrplay_ppm"`. Змінні середовища: `SDRSCAN_BACKEND=sdrplay`,
  `SDRSCAN_SDRPLAY_SERIAL`, `SDRSCAN_SDRPLAY_SAMPLE_RATE`, `SDRSCAN_SDRPLAY_PPM`,
  `SDRSCAN_SDRPLAY_API` (шлях до `sdrplay_api.dll`). Запуск без GUI:
  `server\windows\run-sdrplay.ps1`.
- Смуга каналу, профіль, сканер, IQ-записи, запис WAV і транкинг DSD-FME працюють так
  само, як з RTL-SDR; RF gain у клієнті діє і для SDRplay (`auto` = AGC, 0…50 дБ
  відповідає gain reduction 59…20 дБ). Частота дискретизації від клієнта — лише
  2.0–3.2 MS/s (менші значення API SDRplay не підтримує для цього потоку).

### Вікно сервера

У вікні власний заголовок із вкладками **Сервер**, **Сканування**, **Налаштування**,
кнопкою **⟳ Оновлення** та кнопками керування вікном.

- **Сервер** — статус, кнопки **▶ Запустити / ■ Зупинити**, список підключених клієнтів,
  адреси для клієнтів (`IP:47391`), журнал подій. Кнопка згортання ховає вікно в трей;
  сервер і `rtl_tcp` продовжують працювати. Закриття (×) питає: згорнути в трей,
  закрити програму чи скасувати (можна запам'ятати вибір у `server-gui.json`).
- **Сканування** — поточний профіль (JSON), кнопки ProScan (**Імпорт**, **Експорт**,
  **Очистити список**). Тут профіль змінюється одразу на сервері.
- **Налаштування** — групи:
  - **СЕРВЕР:** адреса (`0.0.0.0`), порт, режим емулятора (mock);
  - **RTL-SDR / RTL_TCP:** хост/порт `rtl_tcp` (типово `127.0.0.1:1234`), підсилення
    (`auto` або число, напр. `28.0` дБ), автозапуск `rtl_tcp.exe`;
  - **ЗБЕРІГАННЯ:** `retention_hours` (типово 72), `max_record_seconds` (типово 30),
    тека даних (`%LOCALAPPDATA%\SdrScan\data`), **тека IQ-записів**;
  - **АВТОЗАПУСК:** запускати сервер при відкритті вікна / при старті Windows.
  Кнопка **📂 Конфіг** відкриває `%LOCALAPPDATA%\SdrScan\config.json`.
  Після зміни полів натисніть **Зберегти налаштування** та за потреби перезапустіть
  сервер.

### Запуск із реальним донглом

1. У «Налаштуваннях» зніміть «Режим емулятора (mock)», увімкніть «Запускати rtl_tcp
   автоматично», за бажанням задайте фіксоване підсилення.
2. **Зберегти налаштування** → вкладка «Сервер» → **▶ Запустити**.
3. У журналі з'являться рядки запуску `rtl_tcp` і підключення до `127.0.0.1:1234`.
4. Якщо донгл від'єднати й підключити знову, сервер сам перезапускає `rtl_tcp` і
   відновлює роботу.

### Де що лежить (Windows)

| Шлях | Призначення |
|---|---|
| `%LOCALAPPDATA%\SdrScan\config.json` | Налаштування сервера |
| `%LOCALAPPDATA%\SdrScan\server-gui.json` | Налаштування вікна сервера |
| `%LOCALAPPDATA%\SdrScan\state.json` | Стан для вікна сервера |
| `%LOCALAPPDATA%\SdrScan\data\profile.json` | Поточний профіль сканування |
| `%LOCALAPPDATA%\SdrScan\data\sdrscan.sqlite3` | База метаданих записів |
| `%LOCALAPPDATA%\SdrScan\data\audio\РІК\МІСЯЦЬ\ДЕНЬ\*.wav` | WAV-записи сигналів |
| `%LOCALAPPDATA%\SdrScan\data\iq_recordings\` (або задана тека) | IQ-записи (cu8) |
| `%LOCALAPPDATA%\SdrScan\data\last_tune.json` | Остання ручна частота/VFO/режим |

## Linux

```bash
sudo apt install rtl-sdr python3-venv python3-pip
tar xzf sdrscan-server-linux.tar.gz
cd sdrscan-server-linux/linux
chmod +x install.sh run.sh run-rtl.sh run-mock.sh configure.sh
./install.sh

# реальний донгл: rtl_tcp має слухати 127.0.0.1:1234
rtl_tcp -a 127.0.0.1 -p 1234 &
./run-rtl.sh

# або без донгла
./run-mock.sh
```

- Права на донгл: користувач має бути в групі `plugdev` (пакет `rtl-sdr` ставить
  udev-правила). Після `sudo usermod -aG plugdev $USER` перезайдіть у сесію.
- Віддалений `rtl_tcp`: `SDRSCAN_RTL_TCP_HOST=192.168.1.50 ./run-rtl.sh`.
- Автозапуск: шаблон `sdrscan.service` → `/etc/systemd/system/`, виправте `User`,
  `WorkingDirectory`, `ExecStart`, далі `systemctl daemon-reload`, `enable --now`.
- Файрвол: `sudo ufw allow 47391/tcp`.
- Налаштування: `sdrscan-server-linux/config.json` (або `./configure.sh`), дані —
  `sdrscan-server-linux/data/`.
- Ті самі можливості сканера, смуг, IQ-записів і фільтра шуму, що й на Windows
  (спільний Python-код `server/core/app`).

## Android

APK `Сервер\Android\SdrScan-Server.apk` (~47 МБ) містить Python-сервер, `librtlsdr`,
`rtl_tcp` і вбудований **DSD-FME** (arm64-v8a, x86_64). Termux і root не потрібні.

### Підключення донгла

1. Підключіть RTL-SDR через OTG. Вкладка **USB / RTL-SDR** → **Оновити** → у списку
   з'явиться `RTL2838UHIDIR (0bda:2838)`.
2. Виберіть режим **B — librtlsdr через JNI (у процесі)** (рекомендовано) або **A —
   rtl_tcp окремим процесом**. Для перевірки без донгла — **Емулятор**.
3. **Запустити USB** → дозвольте доступ до USB (за можливості «Завжди дозволяти»).
4. Вкладка **Сервер** → порт `47391` → **Запустити**. Сервер покаже адреси для клієнтів.

### Автозапуск і фон

- Перемикач **«Автозапуск при старті системи»** на вкладці «Сервер».
- Після перезавантаження Android скидає USB-дозвіл; на заблокованому екрані сервер
  стартує в режимі емулятора, а після розблокування автоматично підключає донгл і
  перемикається на USB (журнал: `USB після розблокування: ок`).
- **«Автопідтвердження USB»** (служба спеціальних можливостей) сама натискає системний
  діалог USB. Для Android 13+ спершу: Налаштування → Застосунки → SDR Scan Server → ⋮
  → «Дозволити обмежені налаштування».
- Кнопка **«Дозволити фон»** виключає оптимізацію батареї. На OnePlus/OxygenOS увімкніть
  Автозапуск (Налаштування → Батарея → Автозапуск), на Xiaomi/MIUI — Безпека → Дозволи
  → Автозапуск.
- Кнопка **«Тест старту»** перевіряє ту саму послідовність автозапуску без ребута;
  блок «Автозапуск: останні події» показує журнал.

## Спільні налаштування сервера

- `bandwidth_by_mode` — смуги демодулятора за режимами (Гц), їх задають у клієнті в
  «Налаштуваннях частот»; сервер зберігає їх у `config.json` і застосовує до активного
  режиму. Значення за замовчуванням: `nfm 12500`, `am 9000`, `usb/lsb 3000`,
  `wfm 200000`, `p25/dmr/nxdn96 12500`, `nxdn 8000`.
- `iq_recordings_dir` — тека для IQ-записів (порожньо = `data/iq_recordings`); її можна
  змінити в сервері Windows (поле «Тека IQ-записів») або клієнті (вкладка «Аналіз
  записів» → **📁 Папка IQ…**).
- `spectrum_fft`, `sample_rate`, `spectrum_avg`, `spectrum_flatten`, `noise_gate` —
  спільні параметри панорами/водоспаду й фільтра шуму.
- `rtl_gain` — `"auto"` або число дБ; змінюється з клієнта (повзунок RF gain) і
  зберігається.
- `dsd_trunking`, `dsd_channel_map`, `dsd_group_list` — транкинг DSD-FME.

Повний перелік полів `config.json` і змінних середовища — у
[Reference-and-Troubleshooting.md](Reference-and-Troubleshooting.md).
