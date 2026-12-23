# SPDX-License-Identifier: GPL-3.0-or-later
param(
    [string]$OutDir = ""
)

# Builds libhackrf.dll for Windows x64 from the vendored libhackrf source
# (android-usb/src/hackrf) and the vendored libusb 1.0.27 (android-usb/src/libusb-1.0.27)
# using the MSVC build tools that ship with Visual Studio 2022.
$ErrorActionPreference = "Stop"

$root = Split-Path -Parent $PSScriptRoot
if (-not $OutDir) { $OutDir = Join-Path $root "vendor\windows-hackrf" }

$vswhere = Join-Path ${env:ProgramFiles(x86)} "Microsoft Visual Studio\Installer\vswhere.exe"
$vsPath = ""
if (Test-Path $vswhere) {
    $vsPath = (& $vswhere -latest -products * -requires Microsoft.VisualStudio.Component.VC.Tools.x86.x64 -property installationPath | Select-Object -First 1)
}
if (-not $vsPath) {
    $fallback = "C:\Program Files\Microsoft Visual Studio\2022\Community"
    if (Test-Path $fallback) { $vsPath = $fallback }
}
if (-not $vsPath) { throw "Visual Studio 2022 C++ build tools not found" }

$msbuild = Join-Path $vsPath "MSBuild\Current\Bin\MSBuild.exe"
$vcvars = Join-Path $vsPath "VC\Auxiliary\Build\vcvars64.bat"
if (-not (Test-Path $msbuild)) { throw "MSBuild not found: $msbuild" }
if (-not (Test-Path $vcvars)) { throw "vcvars64.bat not found: $vcvars" }

$libusbSrc = Join-Path $root "android-usb\src\libusb-1.0.27"
$hackrfSrc = Join-Path $root "android-usb\src\hackrf"
$shimDir = Join-Path $root "android-usb\native\win-pthread"
$work = Join-Path $root "dist\windows-hackrf-build"
New-Item -ItemType Directory -Force -Path $work, $OutDir | Out-Null

Write-Host "== libusb static library =="
& $msbuild (Join-Path $libusbSrc "msvc\libusb_static.vcxproj") /p:Configuration=Release /p:Platform=x64 /m /v:minimal
if ($LASTEXITCODE -ne 0) { throw "libusb build failed" }
$libusbLib = Join-Path $libusbSrc "build\v143\x64\Release\lib\libusb-1.0.lib"
if (-not (Test-Path $libusbLib)) { throw "libusb static library not found: $libusbLib" }

Write-Host "== libhackrf.dll =="
$cmd = "call `"$vcvars`" >nul && cd /d `"$work`" && " +
    "cl /nologo /O2 /MT /LD /D_CRT_SECURE_NO_WARNINGS /DHAVE_STRUCT_TIMESPEC=1 " +
    "/I`"$hackrfSrc`" /I`"$libusbSrc\libusb`" /I`"$shimDir`" " +
    "`"$hackrfSrc\hackrf.c`" `"$libusbLib`" " +
    "/Fe:libhackrf.dll /link /IMPLIB:libhackrf.lib /LIBPATH:`"$work`" setupapi.lib"
Push-Location $work
try {
    cmd /c $cmd
    if ($LASTEXITCODE -ne 0) { throw "libhackrf compile/link failed" }
} finally {
    Pop-Location
}

Copy-Item (Join-Path $work "libhackrf.dll") (Join-Path $OutDir "libhackrf.dll") -Force
Get-Item (Join-Path $OutDir "libhackrf.dll") | Select-Object FullName, Length
