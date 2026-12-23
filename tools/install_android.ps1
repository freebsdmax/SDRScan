# SPDX-License-Identifier: GPL-3.0-or-later
param(
    [string]$Address = "",
    [string]$Adb = "",
    [string]$Distrib = ""
)

$ErrorActionPreference = "Stop"
$root = Split-Path -Parent $PSScriptRoot
if (-not $Distrib) { $Distrib = Join-Path $root "Дистрибутив" }

if (-not $Adb) {
    $candidates = @(
        (Join-Path $env:LOCALAPPDATA "Android\Sdk\platform-tools\adb.exe"),
        "C:\adb\adb.exe"
    )
    foreach ($c in $candidates) { if (Test-Path $c) { $Adb = $c; break } }
}
if (-not $Adb -or -not (Test-Path $Adb)) { throw "adb.exe not found" }

if ($Address) {
    & $Adb connect $Address | Out-Host
    Start-Sleep -Seconds 2
}

$lines = & $Adb devices | Select-Object -Skip 1 | Where-Object { $_ -match "\sdevice$" }
if (-not $lines) {
    Write-Host "No Android device connected."
    Write-Host "On the phone enable Wireless debugging (or connect USB) and pass -Address IP:PORT, e.g.:"
    Write-Host "  powershell -ExecutionPolicy Bypass -File tools\install_android.ps1 -Address 192.168.0.101:43411"
    exit 1
}
$device = ($lines[0] -split "\s+")[0]
Write-Host "Installing to $device"

$apks = @(
    (Join-Path $Distrib "Сервер\Android\SdrScan-Server.apk"),
    (Join-Path $Distrib "Клієнт\Android\SdrScan-Client.apk")
)
foreach ($apk in $apks) {
    if (-not (Test-Path $apk)) { Write-Host "missing $apk"; continue }
    Write-Host "== $apk =="
    & $Adb -s $device install -r $apk | Select-Object -Last 2 | Out-Host
    if ($LASTEXITCODE -ne 0) { throw "install failed for $apk" }
}
Write-Host "Done."
