# SPDX-License-Identifier: GPL-3.0-or-later
param(
    [string[]]$Abis = @("arm64-v8a", "x86_64")
)

$ErrorActionPreference = "Stop"
$sdk = "C:\Users\max\AppData\Local\Android\Sdk"
$ndk = Join-Path $sdk "ndk\27.0.12077973"
$cmake = Join-Path $sdk "cmake\3.22.1\bin\cmake.exe"
$ninja = Join-Path $sdk "cmake\3.22.1\bin\ninja.exe"
$strip = Join-Path $ndk "toolchains\llvm\prebuilt\windows-x86_64\bin\llvm-strip.exe"
$root = "D:\sdrscan\android-dsd"
$jniLibs = "D:\sdrscan\server\android-app\app\src\main\jniLibs"

foreach ($abi in $Abis) {
    $build = Join-Path $root "build\$abi"
    Write-Host "=== DSD-FME $abi ===" -ForegroundColor Cyan

    & $cmake -S $root -B $build -G Ninja `
        "-DCMAKE_MAKE_PROGRAM=$ninja" `
        "-DCMAKE_TOOLCHAIN_FILE=$ndk\build\cmake\android.toolchain.cmake" `
        "-DANDROID_ABI=$abi" `
        "-DANDROID_PLATFORM=android-26" `
        "-DANDROID_STL=c++_static" `
        "-DCMAKE_BUILD_TYPE=Release"
    if ($LASTEXITCODE -ne 0) { throw "configure failed for $abi" }

    & $cmake --build $build
    if ($LASTEXITCODE -ne 0) { throw "build failed for $abi" }

    $exe = Join-Path $build "sdr_dsd_fme"
    if (-not (Test-Path $exe)) { throw "missing executable $exe" }

    # Android only lets an app exec() files from nativeLibraryDir (read-only
    # APK libs), so the PIE executable is packaged under a lib*.so name.
    $dest = Join-Path $jniLibs $abi
    New-Item -ItemType Directory -Force $dest | Out-Null
    $so = Join-Path $dest "libsdr_dsd_fme.so"
    Copy-Item $exe $so -Force
    & $strip --strip-all $so
    if ($LASTEXITCODE -ne 0) { throw "strip failed for $abi" }
    Write-Host "copied to $so" -ForegroundColor Green
}

Get-ChildItem (Join-Path $jniLibs "arm64-v8a"), (Join-Path $jniLibs "x86_64") -Filter "libsdr_dsd_fme.so" |
    Select-Object FullName, Length, LastWriteTime
