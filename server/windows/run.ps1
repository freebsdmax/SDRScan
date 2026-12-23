# SPDX-License-Identifier: GPL-3.0-or-later
param(
    [string]$BindHost = "",
    [int]$Port = 0
)

$ErrorActionPreference = "Stop"

$server = Split-Path -Parent $PSScriptRoot
$core = Join-Path $server "core"
$py = Join-Path $PSScriptRoot ".venv\Scripts\python.exe"

if (-not (Test-Path $py)) {
    & (Join-Path $PSScriptRoot "install.ps1")
}

$env:PYTHONPATH = $core
if ($BindHost) { $env:SDRSCAN_HOST = $BindHost }
if ($Port -gt 0) { $env:SDRSCAN_PORT = "$Port" }

Set-Location $core
Write-Host "Settings: $server\config.json"
Write-Host "SDR Scan is starting - the listen address is printed below"
& $py -m app.main
