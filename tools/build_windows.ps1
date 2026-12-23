# SPDX-License-Identifier: GPL-3.0-or-later
param(
    [string]$Version = "",
    [string]$Configuration = "Release",
    [switch]$SkipServer,
    [switch]$SkipClient,
    [switch]$SkipInstaller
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

if (-not $SkipClient) {
    Write-Host "== dotnet publish: client =="
    Remove-Item (Join-Path $clientOut "*") -Force -Recurse -ErrorAction SilentlyContinue
    & dotnet publish (Join-Path $root "client\windows\SdrScan.Wpf\SdrScan.Wpf.csproj") @publishArgs -o $clientOut
    if ($LASTEXITCODE -ne 0) { throw "client publish failed" }
}

if (-not $SkipServer) {
    Write-Host "== dotnet publish: server GUI =="
    Remove-Item (Join-Path $serverGuiOut "*") -Force -Recurse -ErrorAction SilentlyContinue
    & dotnet publish (Join-Path $root "server\windows-gui\SdrScan.ServerGui\SdrScan.ServerGui.csproj") @publishArgs -o $serverGuiOut
    if ($LASTEXITCODE -ne 0) { throw "server GUI publish failed" }

    Write-Host "== PyInstaller: server core =="
    $venvPy = Join-Path $root "server\windows\.venv\Scripts\python.exe"
    $py = if (Test-Path $venvPy) { $venvPy } else { "python" }
    & $py -c "import PyInstaller" 2>$null
    if ($LASTEXITCODE -ne 0) {
        throw "PyInstaller is not installed for '$py' (pip install -r server/requirements.txt pyinstaller)"
    }
    Remove-Item (Join-Path $serverOut "sdrscan-server.exe") -Force -ErrorAction SilentlyContinue
    & $py -m PyInstaller --noconfirm --clean --distpath $serverOut --workpath $work (Join-Path $root "server\windows\sdrscan-server.spec")
    if ($LASTEXITCODE -ne 0) { throw "PyInstaller failed" }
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
