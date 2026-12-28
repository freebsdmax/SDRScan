@echo off
setlocal enabledelayedexpansion
set "LOG=%TEMP%\sdrscan-uhd-driver-install.log"
set "RC=0"
echo === SDR Scan UHD USB driver install === > "%LOG%"
for %%F in ("%~dp0*.inf") do (
  echo --- %%~nxF --- >> "%LOG%"
  "%SystemRoot%\System32\pnputil.exe" /add-driver "%%~fF" /install >> "%LOG%" 2>&1
  if errorlevel 1 set "RC=1"
)
exit /b %RC%