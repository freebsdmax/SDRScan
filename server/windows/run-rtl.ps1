# SPDX-License-Identifier: GPL-3.0-or-later
param(
    [string]$RtlHost = "127.0.0.1",
    [int]$RtlPort = 1234,
    [switch]$StartRtlTcp,
    [string]$RtlTcpExe = "rtl_tcp.exe"
)

$env:SDRSCAN_BACKEND = "rtltcp"
$env:SDRSCAN_RTL_TCP_HOST = $RtlHost
$env:SDRSCAN_RTL_TCP_PORT = "$RtlPort"

if ($StartRtlTcp) {
    Write-Host "Starting $RtlTcpExe on port $RtlPort"
    Start-Process $RtlTcpExe -ArgumentList "-a", "0.0.0.0", "-p", "$RtlPort"
    Start-Sleep -Seconds 1
}

& (Join-Path $PSScriptRoot "run.ps1") @args
