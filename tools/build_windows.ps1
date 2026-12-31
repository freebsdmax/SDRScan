# SPDX-License-Identifier: GPL-3.0-or-later
param(
    [string]$Version = "",
    [string]$Configuration = "Release",
    [switch]$SkipServer,
    [switch]$SkipClient,
    [switch]$SkipInstaller,
    [switch]$SkipRust,
    # Build cargo with --offline (dependencies must already be in the local cargo cache).
    [switch]$Offline,
    # Optional local NuGet feed (folder) for offline .NET restore/publish.
    [string]$NuGetSource = ""
)

$ErrorActionPreference = "Stop"

$root = Split-Path -Parent $PSScriptRoot
if (-not $Version) { $Version = (Get-Content (Join-Path $root "VERSION") -Raw).Trim() }
# NuGet/MSBuild Version must be SemVer (0.2.5a -> 0.2.5-a); the display and
# informational version keep the user-facing suffix (0.2.5a).
$packageVersion = $Version
if ($packageVersion -match '^(\d+\.\d+\.\d+)([A-Za-z].*)$') {
    $packageVersion = "$($Matches[1])-$($Matches[2])"
}
$distWin = Join-Path $root "dist\windows"
$clientOut = Join-Path $distWin "client-build"
$serverGuiOut = Join-Path $distWin "server-gui-build"
$serverOut = Join-Path $distWin "build"
$work = Join-Path $distWin "pywork"

New-Item -ItemType Directory -Force -Path $distWin, $clientOut, $serverGuiOut, $serverOut | Out-Null

$publishArgs = @(
    "-c", $Configuration,
    "-r", "win-x64",
    "--self-contained", "true",
    "-p:PublishSingleFile=true",
    "-p:IncludeNativeLibrariesForSelfExtract=true",
    "-p:EnableCompressionInSingleFile=true",
    "-p:DebugType=none",
    "-p:Version=$packageVersion",
    "-p:InformationalVersion=$Version"
)

function Publish-DotnetProject {
    param([string]$Project, [string]$OutDir, [string]$Label)
    if ($NuGetSource) {
        Write-Host "== dotnet restore ($Label, offline feed: $NuGetSource) =="
        & dotnet restore $Project -r win-x64 --source $NuGetSource `
            -p:RestoreIgnoreFailedSources=true -p:NuGetAudit=false
        if ($LASTEXITCODE -ne 0) { throw "$Label restore failed" }
        & dotnet publish $Project @publishArgs --no-restore -o $OutDir
    } else {
        & dotnet publish $Project @publishArgs -o $OutDir
    }
    if ($LASTEXITCODE -ne 0) { throw "$Label publish failed" }
}

if (-not $SkipClient) {
    Write-Host "== dotnet publish: client =="
    Remove-Item (Join-Path $clientOut "*") -Force -Recurse -ErrorAction SilentlyContinue
    Publish-DotnetProject (Join-Path $root "client\windows\SdrScan.Wpf\SdrScan.Wpf.csproj") $clientOut "client"
    $clientDsd = Join-Path $root "vendor\windows-dsd-fme"
    if (Test-Path $clientDsd) {
        $dstDsd = Join-Path $clientOut "dsd-fme"
        New-Item -ItemType Directory -Force -Path $dstDsd | Out-Null
        Copy-Item (Join-Path $clientDsd "*") $dstDsd -Recurse -Force
    }
}

if (-not $SkipServer) {
    Write-Host "== dotnet publish: server GUI =="
    Remove-Item (Join-Path $serverGuiOut "*") -Force -Recurse -ErrorAction SilentlyContinue
    Publish-DotnetProject (Join-Path $root "server\windows-gui\SdrScan.ServerGui\SdrScan.ServerGui.csproj") $serverGuiOut "server GUI"

    Write-Host "== PyInstaller: server core =="
    $venvPy = Join-Path $root "server\windows\.venv\Scripts\python.exe"
    $py = if (Test-Path $venvPy) { $venvPy } else { "python" }
    & $py -c "import PyInstaller" 2>$null
    if ($LASTEXITCODE -ne 0) {
        throw "PyInstaller is not installed for '$py' (pip install -r server/requirements.txt pyinstaller)"
    }
    Remove-Item (Join-Path $serverOut "sdrscan-server.exe") -Force -ErrorAction SilentlyContinue
    Remove-Item (Join-Path $serverOut "_internal") -Recurse -Force -ErrorAction SilentlyContinue
    Remove-Item (Join-Path $serverOut "sdrscan-server") -Recurse -Force -ErrorAction SilentlyContinue
    & $py -m PyInstaller --noconfirm --clean --distpath $serverOut --workpath $work (Join-Path $root "server\windows\sdrscan-server.spec")
    if ($LASTEXITCODE -ne 0) { throw "PyInstaller failed" }
    # Onedir build: keep sdrscan-server.exe in build root with its _internal
    # folder next to it (no per-start %TEMP%\_MEI extraction).
    $onedir = Join-Path $serverOut "sdrscan-server"
    if (-not (Test-Path (Join-Path $onedir "sdrscan-server.exe"))) {
        throw "PyInstaller onedir output missing: $onedir\sdrscan-server.exe"
    }
    Copy-Item (Join-Path $onedir "sdrscan-server.exe") (Join-Path $serverOut "sdrscan-server.exe") -Force
    if (Test-Path (Join-Path $onedir "_internal")) {
        Move-Item (Join-Path $onedir "_internal") (Join-Path $serverOut "_internal")
    }
    Remove-Item $onedir -Recurse -Force -ErrorAction SilentlyContinue

    Write-Host "== native DSP DLL =="
    & powershell -NoProfile -ExecutionPolicy Bypass -File (Join-Path $root "tools\build_dsp_windows.ps1")
    $dspDll = Join-Path $root "vendor\windows-dsp\sdr_dsp.dll"
    if (Test-Path $dspDll) {
        Copy-Item $dspDll (Join-Path $serverOut "sdr_dsp.dll") -Force
    } else {
        Write-Host "warning: sdr_dsp.dll not built; NumPy DSP fallback will be used"
    }

    Write-Host "== UHD module + helper (optional, B200mini) =="
    $uhdModOut = Join-Path $serverOut "sdrscan-uhd.dll"
    $uhdBridgeOut = Join-Path $serverOut "sdrscan-uhd-bridge.exe"
    $uhdSdk = $env:UHD_DIR
    if (-not $uhdSdk) {
        foreach ($candidate in @(
            (Join-Path $root "vendor\windows-uhd\sdk"),
            (Join-Path ${env:ProgramFiles} "UHD")
        )) {
            if ($candidate -and (Test-Path (Join-Path $candidate "include\uhd\version.hpp"))) {
                $uhdSdk = $candidate
                break
            }
        }
    }
    $uhdDllFresh = $false
    $uhdBridgeFresh = $false
    $boostRoot = $env:BOOST_ROOT
    $boostOk = $boostRoot -and (Test-Path (Join-Path $boostRoot "boost\core\noncopyable.hpp"))
    if ($uhdSdk -and (Test-Path (Join-Path $uhdSdk "include\uhd\version.hpp")) -and $boostOk) {
        try {
            & powershell -NoProfile -ExecutionPolicy Bypass -File (Join-Path $root "tools\build_uhd_bridge.ps1") -UhdDir $uhdSdk -BoostDir $boostRoot
            if ($LASTEXITCODE -ne 0) { throw "UHD module build exited $LASTEXITCODE" }
            $freshDll = Join-Path $root "dist\windows\build\sdrscan-uhd.dll"
            if (Test-Path $freshDll) {
                Copy-Item $freshDll (Join-Path $root "vendor\windows-uhd\sdrscan-uhd.dll") -Force
                Copy-Item $freshDll $uhdModOut -Force
                Write-Host "sdrscan-uhd.dll -> $serverOut"
                $uhdDllFresh = $true
            }
            $freshBridge = Join-Path $root "dist\windows\build\sdrscan-uhd-bridge.exe"
            if (Test-Path $freshBridge) {
                Copy-Item $freshBridge (Join-Path $root "vendor\windows-uhd\sdrscan-uhd-bridge.exe") -Force
                Copy-Item $freshBridge $uhdBridgeOut -Force
                Write-Host "sdrscan-uhd-bridge.exe -> $serverOut"
                $uhdBridgeFresh = $true
            }
        } catch {
            Write-Host "warning: UHD module build failed: $_"
        }
    }
    if (-not $uhdDllFresh) {
        $prebuiltDll = Join-Path $root "vendor\windows-uhd\sdrscan-uhd.dll"
        if (Test-Path $prebuiltDll) {
            Copy-Item $prebuiltDll $uhdModOut -Force
            Write-Host "using prebuilt vendor\\windows-uhd\\sdrscan-uhd.dll"
        } else {
            Write-Host "warning: UHD module unavailable; B200mini support disabled"
        }
    }
    if (-not $uhdBridgeFresh) {
        $prebuiltBridge = Join-Path $root "vendor\windows-uhd\sdrscan-uhd-bridge.exe"
        if (Test-Path $prebuiltBridge) {
            Copy-Item $prebuiltBridge $uhdBridgeOut -Force
            Write-Host "using prebuilt vendor\\windows-uhd\\sdrscan-uhd-bridge.exe"
        } else {
            Write-Host "warning: UHD helper exe unavailable; B200 hot-replug recovery limited"
        }
    }

    if (-not $SkipRust) {
        Write-Host "== Rust server =="
        $cargo = $null
        $cargoCmd = Get-Command cargo.exe -ErrorAction SilentlyContinue
        if ($cargoCmd) { $cargo = $cargoCmd.Source }
        if (-not $cargo) {
            $candidates = @(
                (Join-Path $env:USERPROFILE ".cargo\bin\cargo.exe"),
                (Join-Path $env:USERPROFILE ".cargo\bin\cargo")
            )
            $candidates += @(
                Get-ChildItem (Join-Path $env:USERPROFILE ".rustup\toolchains\*\bin\cargo.exe") -ErrorAction SilentlyContinue |
                    Sort-Object FullName -Descending |
                    ForEach-Object { $_.FullName }
            )
            foreach ($candidate in $candidates) {
                if ($candidate -and (Test-Path $candidate)) { $cargo = $candidate; break }
            }
        }
        if (-not $cargo) {
            throw "cargo.exe not found (install the Rust toolchain or pass -SkipRust)"
        }
        $cargoArgs = @("build", "--release", "--locked")
        if ($Offline) { $cargoArgs += "--offline" }
        Push-Location (Join-Path $root "rust-server")
        try {
            & $cargo @cargoArgs
            if ($LASTEXITCODE -ne 0) { throw "Rust server build failed" }
        } finally {
            Pop-Location
        }
        $rustExe = Join-Path $root "rust-server\target\release\sdrscan-server.exe"
        if (-not (Test-Path $rustExe)) { throw "Rust server binary not found: $rustExe" }
        Copy-Item $rustExe (Join-Path $serverOut "sdrscan-server-rust.exe") -Force
        $agentExe = Join-Path $root "rust-server\target\release\sdrscan-agent.exe"
        if (-not (Test-Path $agentExe)) { throw "Rust agent binary not found: $agentExe" }
        Copy-Item $agentExe (Join-Path $serverOut "sdrscan-agent.exe") -Force
    }
}

if (-not $SkipInstaller) {
    $iscc = $null
    $candidates = @(
        (Join-Path $env:LOCALAPPDATA "Programs\Inno Setup 6\ISCC.exe"),
        (Join-Path ${env:ProgramFiles(x86)} "Inno Setup 6\ISCC.exe"),
        (Join-Path $env:ProgramFiles "Inno Setup 6\ISCC.exe")
    )
    foreach ($candidate in $candidates) {
        if ($candidate -and (Test-Path $candidate)) { $iscc = $candidate; break }
    }
    if (-not $iscc) { throw "ISCC.exe not found (install Inno Setup 6)" }

    Write-Host "== Inno Setup: server =="
    & $iscc "/DMyAppVersion=$Version" (Join-Path $root "installer\windows\server.iss")
    if ($LASTEXITCODE -ne 0) { throw "server installer failed" }

    Write-Host "== Inno Setup: client =="
    & $iscc "/DMyAppVersion=$Version" (Join-Path $root "installer\windows\client.iss")
    if ($LASTEXITCODE -ne 0) { throw "client installer failed" }
}

Get-ChildItem $distWin -Filter "*Setup.exe" | Sort-Object Name | ForEach-Object {
    "{0}  {1:N1} MB" -f $_.Name, ($_.Length / 1MB)
}
