# SPDX-License-Identifier: GPL-3.0-or-later
$ErrorActionPreference = "Stop"

$root = $PSScriptRoot
$project = Join-Path $root "SdrScan.Wpf\SdrScan.Wpf.csproj"
$output = Join-Path $root "publish"

Write-Host "Building SDR Scan for Windows..."
dotnet publish $project -c Release -r win-x64 --self-contained false -o $output

Write-Host ""
Write-Host "Done: $output\SdrScan.exe"
