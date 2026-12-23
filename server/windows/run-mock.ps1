# SPDX-License-Identifier: GPL-3.0-or-later
$env:SDRSCAN_BACKEND = "mock"
& (Join-Path $PSScriptRoot "run.ps1") @args
