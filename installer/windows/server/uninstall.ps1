# SPDX-License-Identifier: GPL-3.0-or-later
$name = "SDR Scan Server"
$dest = Split-Path -Parent $MyInvocation.MyCommand.Path

Remove-Item (Join-Path ([Environment]::GetFolderPath("Programs")) $name) -Recurse -Force -ErrorAction SilentlyContinue
Remove-Item (Join-Path ([Environment]::GetFolderPath("Desktop")) "$name.lnk") -Force -ErrorAction SilentlyContinue
Remove-Item "HKCU:\Software\Microsoft\Windows\CurrentVersion\Uninstall\SdrScanServer" -Recurse -Force -ErrorAction SilentlyContinue

Start-Process -FilePath "cmd.exe" -ArgumentList "/c", "timeout /t 2 >nul & rmdir /s /q `"$dest`"" -WindowStyle Hidden
