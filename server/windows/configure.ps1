# SPDX-License-Identifier: GPL-3.0-or-later
$ErrorActionPreference = "Stop"

$server = Split-Path -Parent $PSScriptRoot
$core = Join-Path $server "core"
$py = Join-Path $PSScriptRoot ".venv\Scripts\python.exe"

if (-not (Test-Path $py)) {
    $py = "python"
}

& $py (Join-Path $core "tools\configure.py")
