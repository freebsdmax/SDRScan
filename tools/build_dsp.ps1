# SPDX-License-Identifier: GPL-3.0-or-later
param(
    [string[]]$Abis = @("arm64-v8a", "armeabi-v7a", "x86_64")
)

$ErrorActionPreference = "Stop"
$sdk = "C:\Users\max\AppData\Local\Android\Sdk"
$ndk = Join-Path $sdk "ndk\27.0.12077973"
$cmake = Join-Path $sdk "cmake\3.22.1\bin\cmake.exe"
$ninja = Join-Path $sdk "cmake\3.22.1\bin\ninja.exe"
$root = "D:\sdrscan\android-dsp"
$jniLibs = "D:\sdrscan\server\android-app\app\src\main\jniLibs"

foreach ($abi in $Abis) {
    $build = Join-Path $root "build\$abi"
    Write-Host "=== DSP $abi ===" -ForegroundColor Cyan
    & $cmake -S $root -B $build -G Ninja `
        "-DCMAKE_MAKE_PROGRAM=$ninja" `
        "-DCMAKE_TOOLCHAIN_FILE=$ndk\build\cmake\android.toolchain.cmake" `
        "-DANDROID_ABI=$abi" `
        "-DANDROID_PLATFORM=android-26" `
        "-DCMAKE_BUILD_TYPE=Release"
    if ($LASTEXITCODE -ne 0) { throw "configure failed for $abi" }

    & $cmake --build $build
    if ($LASTEXITCODE -ne 0) { throw "build failed for $abi" }

    $lib = Join-Path $build "libsdrscan_dsp.so"
    if (-not (Test-Path $lib)) { throw "missing $lib" }
    $dest = Join-Path $jniLibs $abi
    New-Item -ItemType Directory -Force -Path $dest | Out-Null
    Copy-Item $lib (Join-Path $dest "libsdrscan_dsp.so") -Force
    Write-Host "copied to $dest" -ForegroundColor Green
}

Get-ChildItem $jniLibs -Recurse -Filter "libsdrscan_dsp.so" | Select-Object FullName, Length
