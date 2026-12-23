# SPDX-License-Identifier: GPL-3.0-or-later
param(
    [string[]]$Abis = @("arm64-v8a", "x86_64")
)

$ErrorActionPreference = "Stop"
$sdk = "C:\Users\max\AppData\Local\Android\Sdk"
$ndk = Join-Path $sdk "ndk\27.0.12077973"
$cmake = Join-Path $sdk "cmake\3.22.1\bin\cmake.exe"
$ninja = Join-Path $sdk "cmake\3.22.1\bin\ninja.exe"
$root = "D:\sdrscan\android-usb"
$jniLibs = "D:\sdrscan\server\android-app\app\src\main\jniLibs"

foreach ($abi in $Abis) {
    $build = Join-Path $root "build\$abi"
    Write-Host "=== $abi ===" -ForegroundColor Cyan

    & $cmake -S (Join-Path $root "native") -B $build -G Ninja `
        "-DCMAKE_MAKE_PROGRAM=$ninja" `
        "-DCMAKE_TOOLCHAIN_FILE=$ndk\build\cmake\android.toolchain.cmake" `
        "-DANDROID_ABI=$abi" `
        "-DANDROID_PLATFORM=android-26" `
        "-DCMAKE_BUILD_TYPE=Release"
    if ($LASTEXITCODE -ne 0) { throw "configure failed for $abi" }

    & $cmake --build $build
    if ($LASTEXITCODE -ne 0) { throw "build failed for $abi" }

    $lib = Join-Path $build "libsdrusb.so"
    $exe = Join-Path $build "sdr_rtl_tcp"
    $fobos = Join-Path $build "libfobosusb.so"
    $hackrf = Join-Path $build "libhackrfusb.so"
    if (-not (Test-Path $lib)) { throw "missing $lib" }
    if (-not (Test-Path $exe)) { throw "missing $exe" }
    if (-not (Test-Path $fobos)) { throw "missing $fobos" }
    if (-not (Test-Path $hackrf)) { throw "missing $hackrf" }

    $dest = Join-Path $jniLibs $abi
    New-Item -ItemType Directory -Force -Path $dest | Out-Null
    Copy-Item $lib (Join-Path $dest "libsdrusb.so") -Force
    Copy-Item $exe (Join-Path $dest "libsdr_rtl_tcp.so") -Force
    Copy-Item $fobos (Join-Path $dest "libfobosusb.so") -Force
    Copy-Item $hackrf (Join-Path $dest "libhackrfusb.so") -Force
    Write-Host "copied to $dest" -ForegroundColor Green
}

Get-ChildItem $jniLibs -Recurse -File | Select-Object FullName, Length
