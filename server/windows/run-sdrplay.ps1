# SPDX-License-Identifier: GPL-3.0-or-later
param(
    [string]$SdrplaySerial = "",
    [int]$SampleRate = 2400000
)

$env:SDRSCAN_BACKEND = "sdrplay"
if ($SdrplaySerial) { $env:SDRSCAN_SDRPLAY_SERIAL = $SdrplaySerial }
if ($SampleRate -gt 0) { $env:SDRSCAN_SDRPLAY_SAMPLE_RATE = "$SampleRate" }

& (Join-Path $PSScriptRoot "run.ps1") @args
