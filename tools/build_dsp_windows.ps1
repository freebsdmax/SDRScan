# SPDX-License-Identifier: GPL-3.0-or-later
# Build the optional native DSP DLL for the Windows server (MSVC).
param(
    [string]$OutDir = ""
)
$ErrorActionPreference = "Stop"
$root = Split-Path -Parent $PSScriptRoot
if (-not $OutDir) { $OutDir = Join-Path $root "vendor\windows-dsp" }
New-Item -ItemType Directory -Force -Path $OutDir | Out-Null

$vcvars = $null
$candidates = @()
$vswhere = Join-Path ${env:ProgramFiles(x86)} "Microsoft Visual Studio\Installer\vswhere.exe"
if (Test-Path $vswhere) {
    $vs = & $vswhere -latest -products * -requires Microsoft.VisualStudio.Component.VC.Tools.x86.x64 -property installationPath
    if ($vs) { $candidates += (Join-Path $vs "VC\Auxiliary\Build\vcvars64.bat") }
}
$candidates += @(
    (Join-Path "C:\Program Files\Microsoft Visual Studio\2022\Community" "VC\Auxiliary\Build\vcvars64.bat"),
    (Join-Path "C:\Program Files\Microsoft Visual Studio\2022\BuildTools" "VC\Auxiliary\Build\vcvars64.bat"),
    (Join-Path "C:\Program Files\Microsoft Visual Studio\2022\Professional" "VC\Auxiliary\Build\vcvars64.bat")
)
foreach ($candidate in $candidates) {
    if ($candidate -and (Test-Path $candidate)) { $vcvars = $candidate; break }
}
if (-not $vcvars) {
    Write-Host "MSVC vcvars64.bat not found; native DSP DLL will not be built (NumPy fallback used)."
    exit 0
}
$src = Join-Path $root "android-dsp\dsp.c"
$dll = Join-Path $OutDir "sdr_dsp.dll"
$obj = Join-Path $OutDir "dsp.obj"
if (Test-Path $dll) { Remove-Item $dll -Force }
if (Test-Path $obj) { Remove-Item $obj -Force }
# Build for the baseline x64 target (SSE2).  /arch:AVX2 emitted AVX2/FMA
# instructions into sdr_dsp.dll and crashed Python-core servers on CPUs
# without AVX2 with STATUS_ILLEGAL_INSTRUCTION (WinError 0xc000001d).
$cmd = "call `"$vcvars`" >nul && cl /nologo /O2 /fp:fast /LD `"$src`" /Fo`"$obj`" /Fe`"$dll`""
& cmd.exe /c $cmd
if ($LASTEXITCODE -ne 0 -or -not (Test-Path $dll)) {
    throw "native DSP build failed (exit $LASTEXITCODE)"
}
Write-Host "native DSP built: $dll"
Get-ChildItem $OutDir -Filter "sdr_dsp.*" | ForEach-Object {
    "{0}  {1:N1} KB" -f $_.Name, ($_.Length / 1KB)
}

