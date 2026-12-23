# SPDX-License-Identifier: GPL-3.0-or-later
param(
    [string]$FobosSerial = "",
    [int]$SampleRate = 8000000
)

$env:SDRSCAN_BACKEND = "fobos"
if ($FobosSerial) { $env:SDRSCAN_FOBOS_SERIAL = $FobosSerial }
if ($SampleRate -gt 0) { $env:SDRSCAN_FOBOS_SAMPLE_RATE = "$SampleRate" }

& (Join-Path $PSScriptRoot "run.ps1") @args
