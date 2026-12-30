# SPDX-License-Identifier: GPL-3.0-or-later
param([switch]$Quiet)

$ErrorActionPreference = "Stop"

$name = "SDR Scan Server"
$exeName = "sdrscan-server.exe"
$dest = Join-Path $env:LOCALAPPDATA "Programs\SDR Scan Server"

New-Item -ItemType Directory -Force -Path $dest | Out-Null
Copy-Item (Join-Path $PSScriptRoot $exeName) $dest -Force
if (Test-Path (Join-Path $PSScriptRoot "_internal")) {
    Copy-Item (Join-Path $PSScriptRoot "_internal") $dest -Recurse -Force
}
Copy-Item (Join-Path $PSScriptRoot "README.txt") $dest -Force -ErrorAction SilentlyContinue
Copy-Item (Join-Path $PSScriptRoot "uninstall.ps1") $dest -Force

$cmd = "@echo off`r`npowershell -NoProfile -ExecutionPolicy Bypass -File `"%~dp0uninstall.ps1`""
Set-Content -Path (Join-Path $dest "uninstall.cmd") -Value $cmd -Encoding ASCII

$ws = New-Object -ComObject WScript.Shell

$startDir = Join-Path ([Environment]::GetFolderPath("Programs")) $name
New-Item -ItemType Directory -Force -Path $startDir | Out-Null
$lnk = $ws.CreateShortcut((Join-Path $startDir "$name.lnk"))
$lnk.TargetPath = Join-Path $dest $exeName
$lnk.WorkingDirectory = $dest
$lnk.Description = $name
$lnk.Save()

$desktop = [Environment]::GetFolderPath("Desktop")
$lnk2 = $ws.CreateShortcut((Join-Path $desktop "$name.lnk"))
$lnk2.TargetPath = Join-Path $dest $exeName
$lnk2.WorkingDirectory = $dest
$lnk2.Description = $name
$lnk2.Save()

$key = "HKCU:\Software\Microsoft\Windows\CurrentVersion\Uninstall\SdrScanServer"
New-Item -Path $key -Force | Out-Null
Set-ItemProperty $key DisplayName $name
Set-ItemProperty $key DisplayVersion "0.2.6e"
Set-ItemProperty $key Publisher "SDR Scan"
Set-ItemProperty $key InstallLocation $dest
Set-ItemProperty $key DisplayIcon (Join-Path $dest $exeName)
Set-ItemProperty $key UninstallString "`"$dest\uninstall.cmd`""
New-ItemProperty -Path $key -Name NoModify -Value 1 -PropertyType DWord -Force | Out-Null
New-ItemProperty -Path $key -Name NoRepair -Value 1 -PropertyType DWord -Force | Out-Null

if (-not $Quiet) {
    Add-Type -AssemblyName System.Windows.Forms
    [System.Windows.Forms.MessageBox]::Show(
        "$name встановлено.`n`nЗапуск: Пуск → $name`nНалаштування: %LOCALAPPDATA%\SdrScan\config.json",
        $name, "OK", "Information"
    ) | Out-Null
}
