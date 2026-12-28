@echo off
setlocal
set "UHD_IMAGES_DIR=%~dp0uhd-images"
"%~dp0uhd_find_devices.exe" %*
set "RC=%ERRORLEVEL%"
echo.
if "%RC%"=="0" (echo UHD OK) else (echo UHD exit code %RC%)
pause
exit /b %RC%
