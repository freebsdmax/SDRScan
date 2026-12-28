# SPDX-License-Identifier: GPL-3.0-or-later
$ErrorActionPreference = "Stop"

$root = "D:\sdrscan"
$dist = Join-Path $root "dist\windows"
$serverStage = Join-Path $dist "server-stage"
$clientStage = Join-Path $dist "client-stage"

New-Item -ItemType Directory -Force $serverStage, $clientStage | Out-Null

Copy-Item (Join-Path $dist "build\sdrscan-server.exe") $serverStage -Force
if (Test-Path (Join-Path $dist "build\_internal")) {
    Copy-Item (Join-Path $dist "build\_internal") $serverStage -Recurse -Force
}
if (Test-Path (Join-Path $dist "build\sdrscan-server-rust.exe")) {
    Copy-Item (Join-Path $dist "build\sdrscan-server-rust.exe") $serverStage -Force
}
Copy-Item (Join-Path $root "installer\windows\server\install.ps1") $serverStage -Force
Copy-Item (Join-Path $root "installer\windows\server\uninstall.ps1") $serverStage -Force
Copy-Item (Join-Path $root "installer\windows\server\install.cmd") $serverStage -Force
Copy-Item (Join-Path $root "installer\windows\server\README.txt") $serverStage -Force

Copy-Item (Join-Path $dist "client-build\SdrScan.exe") $clientStage -Force
Copy-Item (Join-Path $root "installer\windows\client\install.ps1") $clientStage -Force
Copy-Item (Join-Path $root "installer\windows\client\uninstall.ps1") $clientStage -Force
Copy-Item (Join-Path $root "installer\windows\client\install.cmd") $clientStage -Force
Copy-Item (Join-Path $root "installer\windows\client\README.txt") $clientStage -Force

function New-Sed {
    param([string]$Stage, [string]$Target, [string]$Friendly)

    $files = @(Get-ChildItem $Stage -File | Select-Object -ExpandProperty Name)
    $strings = for ($i = 0; $i -lt $files.Count; $i++) { "FILE$i=`"$($files[$i])`"" }
    $sources = for ($i = 0; $i -lt $files.Count; $i++) { "%FILE$i%=" }

    $sed = @"
[Version]
Class=IEXPRESS
SEDVersion=3
[Options]
PackagePurpose=InstallApp
ShowInstallProgramWindow=0
HideExtractAnimation=1
UseLongFileName=1
InsideCompressed=0
CAB_FixedSize=0
CAB_ResvCodeSigning=0
RebootMode=N
InstallPrompt=
DisplayLicense=
FinishMessage=
TargetName=$Target
FriendlyName=$Friendly
AppLaunched=install.cmd
PostInstallCmd=<None>
AdminQuietInstCmd=
UserQuietInstCmd=
SourceFiles=SourceFiles
[Strings]
$($strings -join "`r`n")
[SourceFiles]
SourceFiles0=$Stage\
[SourceFiles0]
$($sources -join "`r`n")
"@

    $path = Join-Path $env:TEMP ("sdrscan-" + [guid]::NewGuid().ToString("N") + ".sed")
    Set-Content -Path $path -Value $sed -Encoding ASCII
    return $path
}

$iexpress = Join-Path $env:WINDIR "System32\iexpress.exe"

$serverSed = New-Sed -Stage $serverStage -Target (Join-Path $dist "SDRScan-Server-Setup.exe") -Friendly "SDR Scan Server 0.1"
$clientSed = New-Sed -Stage $clientStage -Target (Join-Path $dist "SDRScan-Client-Setup.exe") -Friendly "SDR Scan Client 0.1"

Write-Host "Building server installer..."
& $iexpress /N /Q $serverSed
Write-Host "Building client installer..."
& $iexpress /N /Q $clientSed

Start-Sleep -Seconds 5
Get-ChildItem $dist -Filter "*Setup.exe" | Select-Object Name, @{n='MB';e={[math]::Round($_.Length/1MB,1)}}
