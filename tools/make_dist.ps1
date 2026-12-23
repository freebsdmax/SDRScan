# SPDX-License-Identifier: GPL-3.0-or-later
$ErrorActionPreference = "Stop"

$root = Split-Path -Parent $PSScriptRoot
$dist = Join-Path $root "dist"
$server = Join-Path $dist "Server"
$client = Join-Path $dist "Client"

# ---------------------------------------------------------------- clean
Remove-Item $server, $client -Recurse -Force -ErrorAction SilentlyContinue
foreach ($dir in @(
        "$server\Windows", "$server\Android", "$server\Linux",
        "$client\Windows", "$client\Android", "$client\Linux"
    )) {
    New-Item -ItemType Directory -Force -Path $dir | Out-Null
}

# ---------------------------------------------------------------- binaries
Copy-Item (Join-Path $dist "windows\SDRScan-Server-Setup.exe") "$server\Windows\SDRScan-Server-Setup.exe" -Force
Copy-Item (Join-Path $dist "android\SdrScan-Server-USB.apk") "$server\Android\SdrScan-Server.apk" -Force
Copy-Item (Join-Path $dist "windows\SDRScan-Client-Setup.exe") "$client\Windows\SDRScan-Client-Setup.exe" -Force
Copy-Item (Join-Path $root "client\android\app\build\outputs\apk\debug\app-debug.apk") "$client\Android\SdrScan-Client.apk" -Force

# ---------------------------------------------------------------- linux bundles
$stage = Join-Path $env:TEMP "sdrscan-dist-stage"
Remove-Item $stage -Recurse -Force -ErrorAction SilentlyContinue
New-Item -ItemType Directory -Force -Path $stage | Out-Null

$srv = Join-Path $stage "sdrscan-server-linux"
New-Item -ItemType Directory -Force -Path "$srv\linux", "$srv\core" | Out-Null
Copy-Item "$root\server\linux\*" "$srv\linux\" -Force
Copy-Item "$root\server\core\app" "$srv\core\app" -Recurse -Force
Copy-Item "$root\server\requirements.txt" "$srv\requirements.txt" -Force
Copy-Item "$root\server\config.json" "$srv\config.json" -Force
Get-ChildItem "$srv" -Recurse -Directory -Filter "__pycache__" | Remove-Item -Recurse -Force

$cli = Join-Path $stage "sdrscan-client-linux"
New-Item -ItemType Directory -Force -Path "$cli\sdrscan_gtk" | Out-Null
Copy-Item "$root\client\linux\sdrscan_gtk\*" "$cli\sdrscan_gtk\" -Recurse -Force
Get-ChildItem "$cli" -Recurse -Directory -Filter "__pycache__" | Remove-Item -Recurse -Force

Push-Location $stage
& tar -czf "$server\Linux\sdrscan-server-linux.tar.gz" "sdrscan-server-linux"
if ($LASTEXITCODE -ne 0) { throw "tar failed for the server bundle" }
& tar -czf "$client\Linux\sdrscan-client-linux.tar.gz" "sdrscan-client-linux"
if ($LASTEXITCODE -ne 0) { throw "tar failed for the client bundle" }
Pop-Location
Remove-Item $stage -Recurse -Force

# ---------------------------------------------------------------- readme
$utf8 = New-Object System.Text.UTF8Encoding($false)
$utf8Bom = New-Object System.Text.UTF8Encoding($true)

$serverReadme = @"
SDR Scan Server 0.1.0 — дистрибутиви
Дата збірки: 13.12.2026

Windows\SDRScan-Server-Setup.exe
  Інсталятор для Windows 10/11 x64 (~95 МБ).
  Ставить графічне вікно сервера, сам сервер, rtl_tcp, DLL-бібліотеки
  та Zadig для драйвера WinUSB.
  Після встановлення: «SDR Scan Server» у меню Пуск.
  Типовий порт — 47391. У клієнті IP і порт вводяться окремими полями.

Android\SdrScan-Server.apk
  Сервер для Android 8+ (arm64-v8a, x86_64).
  Python-сервер, rtl_tcp і librtlsdr уже всередині — Termux не потрібен.
  Донгл підключається через OTG:
    вкладка «USB / RTL-SDR» → режим A або B → «Запустити USB» → дозвіл,
    потім вкладка «Сервер» → «Запустити».
  Без донгла можна натиснути «Тест стріму» (синтетичний IQ).

Linux\sdrscan-server-linux.tar.gz
  Розпакуйте та встановіть:
    tar xzf sdrscan-server-linux.tar.gz
    cd sdrscan-server-linux/linux
    ./install.sh
    ./run.sh          # реальний rtl_tcp на 127.0.0.1:1234
    ./run-mock.sh     # без заліза
  Потрібні python3, python3-venv і пакет rtl-sdr.
  systemd-юніт: linux/sdrscan.service

Списки частот ProScan
  Windows-вікно, вкладка «Сканування»:
    - «Імпорт ProScan…» читає CSV або HTML, експортовані ProScan;
    - нові частоти ДОДАЮТЬСЯ до профілю, наявні не затираються;
    - «Експорт ProScan…» зберігає поточний профіль у CSV або HTML;
    - «Очистити список» видаляє всі точки профілю.
  Для авіадіапазону (108–137 МГц і 225–400 МГц) режим ставиться AM,
  для решти — NFM. Позначка Avoid=On у ProScan стає вимкненою точкою.
  Діапазони при експорті розгортаються в окремі частоти за кроком.

FM-мовлення (88–108 МГц)
  У клієнті виберіть режим wfm: це широкосмуговий FM (75 кГц девіація,
  деемфазис 50 мкс). Режим nfm — для вузькосмугових станцій (12.5 кГц).
  Приклад: частота 101.100, режим wfm, «Налаштувати».

Фільтр шуму
  Сервер аналізує спектр демодульованого звуку: плаский спектр — шум,
  він не відкриває запис навіть при сильному рівні. Голос, музика та
  телеграф (вузький тон) записуються, після зникнення сигналу сканер
  чекає hang_ms і продовжує обхід. Вимкнути: "noise_gate": false
  у config.json; поріг — "noise_flatness" (типово 0.50).

RSSI
  RSSI показується в dBFS (0 = повна шкала АЦП). З автоматичним
  підсиленням він майже завжди близький до 0 — це нормально.
  Для інформативного рівня задайте фіксоване підсилення, наприклад
  28.0 дБ, у «Налаштування» → RTL-SDR → «Підсилення, дБ».

Ручний запис
  У клієнті: введіть частоту, виберіть режим, «Налаштувати», потім
  «● Запис». Повторне натискання або зміна частоти зупиняє запис.
  Тривалість обмежується полем «Макс. запис, с» у профілі (0 — як
  на сервері). Ручний запис не залежить від порогу й фільтра шуму.

Веб-інтерфейсу немає — сервер обслуговує лише нативні клієнти.
"@

$clientReadme = @"
SDR Scan Client 0.1.0 — дистрибутиви
Дата збірки: 13.12.2026

Windows\SDRScan-Client-Setup.exe
  Інсталятор нативного клієнта C# / WPF для Windows 10/11 x64 (~64 МБ).
  Після встановлення: «SDR Scan» у меню Пуск.

Android\SdrScan-Client.apk
  Нативний клієнт Kotlin / Jetpack Compose для Android 8+.
  Слухає ефір, пише записи локально, синхронізує пропущене з сервером.

Linux\sdrscan-client-linux.tar.gz
  Нативний клієнт GTK4 + GStreamer:
    tar xzf sdrscan-client-linux.tar.gz
    cd sdrscan-client-linux/sdrscan_gtk
    ./install.sh
    ./run.sh

Списки частот ProScan (Windows-клієнт)
  У «Налаштування частот»:
    - «Імпорт ProScan…» додає частоти з CSV/HTML, не затираючи наявні;
    - «Експорт ProScan…» зберігає список у CSV або HTML;
    - «Очистити список» видаляє всі точки (потім «Застосувати»).

FM-мовлення: у полі «Режим» виберіть wfm (широкосмуговий FM).
Для 101.1 MHz: частота 101.100, режим wfm, «Налаштувати».

RSSI у клієнті — це dBFS. При автоматичному підсиленні він майже
завжди біля нуля; для змістовної шкали задайте фіксоване підсилення
(наприклад 28.0 дБ) у налаштуваннях сервера.

Ручний запис: «Налаштувати» на потрібній частоті, потім «● Запис».
Повторне натискання зупиняє запис; тривалість — «Макс. запис, с».

Підстроювання: кнопки ◀ / ▶ змінюють частоту на крок із сусіднього
поля (кГц) і одразу перестроюють приймач. Клавіші ← / → роблять те
саме. Крок можна змінити вручну (наприклад 5, 12.5, 25).

У клієнті введіть IP-адресу сервера і порт окремими полями
(типовий порт — 47391). Веб-інтерфейсу немає.
"@

[System.IO.File]::WriteAllText("$server\README.txt", $serverReadme, $utf8Bom)
[System.IO.File]::WriteAllText("$client\README.txt", $clientReadme, $utf8Bom)

# ---------------------------------------------------------------- checksums
function Write-Checksums($base) {
    $lines = Get-ChildItem $base -Recurse -File |
        Where-Object { $_.Name -ne "SHA256.txt" } |
        Sort-Object FullName |
        ForEach-Object {
            $rel = $_.FullName.Substring($base.Length + 1).Replace('\', '/')
            $hash = (Get-FileHash $_.FullName -Algorithm SHA256).Hash.ToLower()
            "$hash  $rel"
        }
    [System.IO.File]::WriteAllLines("$base\SHA256.txt", $lines, $utf8)
}

Write-Checksums $server
Write-Checksums $client

# ---------------------------------------------------------------- report
Get-ChildItem $server, $client -Recurse -File |
    Sort-Object FullName |
    ForEach-Object { "{0}  {1,7:N1} MB" -f $_.FullName.Substring($dist.Length + 1), ($_.Length / 1MB) }
