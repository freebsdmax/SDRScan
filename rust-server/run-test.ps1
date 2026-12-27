# SPDX-License-Identifier: GPL-3.0-or-later
# Local test launcher for the Rust SDR Scan server (Windows).
# Default: mock (demo) receiver on 127.0.0.1:47491 with isolated data in ..\test-run\mock
# Examples:
#   .\run-test.ps1                       # mock backend
#   .\run-test.ps1 -Backend rtltcp -RtlHost 127.0.0.1 -RtlPort 1234
#   .\run-test.ps1 -Port 47391 -BindHost 0.0.0.0
param(
    [string]$Backend = "mock",
    [string]$BindHost = "127.0.0.1",
    [int]$Port = 47491,
    [string]$DataHome = "",
    [string]$RtlHost = "127.0.0.1",
    [int]$RtlPort = 1234,
    [switch]$Rebuild
)
$ErrorActionPreference = "Stop"
$root = Split-Path -Parent $MyInvocation.MyCommand.Path
$exe = Join-Path $root "target\release\sdrscan-server.exe"
if ($Rebuild -or -not (Test-Path $exe)) {
    $env:Path = "$env:USERPROFILE\.cargo\bin;$env:Path"
    Push-Location $root
    try { cargo build --release } finally { Pop-Location }
}
if (-not $DataHome) { $DataHome = Join-Path (Split-Path -Parent $root) "test-run\$Backend" }
New-Item -ItemType Directory -Force $DataHome | Out-Null
$env:SDRSCAN_HOME = $DataHome
$env:SDRSCAN_BACKEND = $Backend
$env:SDRSCAN_HOST = $BindHost
$env:SDRSCAN_PORT = "$Port"
$env:SDRSCAN_RTL_TCP_HOST = $RtlHost
$env:SDRSCAN_RTL_TCP_PORT = "$RtlPort"
Write-Host "SDR Scan (Rust) backend=$Backend  ws://${BindHost}:${Port}/ws  home=$DataHome"
& $exe
