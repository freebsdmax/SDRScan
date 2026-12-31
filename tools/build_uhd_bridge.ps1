param(
    [string]$UhdDir = "",
    [string]$BoostDir = "",
    [string]$BuildDir = ""
)

$ErrorActionPreference = "Stop"
$root = Split-Path -Parent $PSScriptRoot
$source = Join-Path $root "native\uhd-bridge"
if (-not $BuildDir) { $BuildDir = Join-Path $source "build" }

function Find-CMake {
    $cmd = Get-Command cmake.exe -ErrorAction SilentlyContinue
    if ($cmd) { return $cmd.Source }
    $candidates = @(
        (Join-Path ${env:ProgramFiles} "CMake\bin\cmake.exe"),
        (Join-Path ${env:ProgramFiles(x86)} "CMake\bin\cmake.exe")
    )
    foreach ($c in $candidates) { if ($c -and (Test-Path $c)) { return $c } }
    return $null
}

$cmake = Find-CMake
if (-not $cmake) { throw "cmake.exe not found; install CMake or pass nothing and build on Linux" }

$cmakeArgs = @("-S", $source, "-B", $BuildDir, "-DCMAKE_BUILD_TYPE=Release")
if ($UhdDir) {
    $cmakeArgs += "-DUHD_ROOT=$UhdDir"
    $cmakeArgs += "-DCMAKE_PREFIX_PATH=$UhdDir"
    # Clear cached locations from an older configure (e.g. a removed SDK).
    $cmakeArgs += "-USDRSCAN_UHD_INCLUDE_DIR"
    $cmakeArgs += "-USDRSCAN_UHD_LIBRARY"
} elseif ($env:UHD_DIR) {
    $cmakeArgs += "-DUHD_ROOT=$($env:UHD_DIR)"
    $cmakeArgs += "-DCMAKE_PREFIX_PATH=$($env:UHD_DIR)"
    $cmakeArgs += "-USDRSCAN_UHD_INCLUDE_DIR"
    $cmakeArgs += "-USDRSCAN_UHD_LIBRARY"
}
if ($BoostDir) {
    $cmakeArgs += "-DBOOST_ROOT=$BoostDir"
    $cmakeArgs += "-USDRSCAN_BOOST_INCLUDE_DIR"
} elseif ($env:BOOST_ROOT) {
    $cmakeArgs += "-DBOOST_ROOT=$($env:BOOST_ROOT)"
    $cmakeArgs += "-USDRSCAN_BOOST_INCLUDE_DIR"
}
& $cmake @cmakeArgs
if ($LASTEXITCODE -ne 0) { throw "UHD bridge configure failed" }
& $cmake --build $BuildDir --config Release
if ($LASTEXITCODE -ne 0) { throw "UHD bridge build failed" }

$exe = Get-ChildItem $BuildDir -Recurse -Filter "sdrscan-uhd-bridge.exe" -ErrorAction SilentlyContinue |
    Select-Object -First 1
if (-not $exe) { throw "sdrscan-uhd-bridge.exe not produced" }
$outDir = Join-Path $root "dist\windows\build"
New-Item -ItemType Directory -Force -Path $outDir | Out-Null
Copy-Item $exe.FullName (Join-Path $outDir "sdrscan-uhd-bridge.exe") -Force
Write-Host "sdrscan-uhd-bridge.exe -> $outDir"
$dll = Get-ChildItem $BuildDir -Recurse -Filter "sdrscan-uhd.dll" -ErrorAction SilentlyContinue |
    Select-Object -First 1
if ($dll) {
    Copy-Item $dll.FullName (Join-Path $outDir "sdrscan-uhd.dll") -Force
    Write-Host "sdrscan-uhd.dll -> $outDir"
} else {
    Write-Host "warning: sdrscan-uhd.dll not produced (Rust will use the bridge process)"
}
