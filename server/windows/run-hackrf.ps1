# SPDX-License-Identifier: GPL-3.0-or-later
param(
    [string]$HackrfSerial = "",
    [int]$SampleRate = 8000000
)

$env:SDRSCAN_BACKEND = "hackrf"
if ($HackrfSerial) { $env:SDRSCAN_HACKRF_SERIAL = $HackrfSerial }
if ($SampleRate -gt 0) { $env:SDRSCAN_HACKRF_SAMPLE_RATE = "$SampleRate" }

& (Join-Path $PSScriptRoot "run.ps1") @args
