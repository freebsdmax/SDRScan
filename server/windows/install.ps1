# SPDX-License-Identifier: GPL-3.0-or-later
$ErrorActionPreference = "Stop"

$server = Split-Path -Parent $PSScriptRoot
$venv = Join-Path $PSScriptRoot ".venv"

if (-not (Test-Path $venv)) {
    Write-Host "Creating virtual environment in $venv"
    python -m venv $venv
}

$py = Join-Path $venv "Scripts\python.exe"
Write-Host "Installing Python dependencies..."
& $py -m pip install --upgrade pip
& $py -m pip install -r (Join-Path $server "requirements.txt")
Write-Host "Done. Start with .\run.ps1 or .\run-mock.ps1"
