SDRplay API installer bundled with SDR Scan
=========================================

File: SDRplay_RSP_API-Windows-3.15.exe
Source: https://www.sdrplay.com/download/hardware-api-windows/
Version: 3.15 (official SDRplay installer, unmodified)
SHA-256: 8ad5c36f1ca26cf7a61010c3f3c80dae69d4468ef5e59f7a0d42fb135a1c7326

The SDR Scan server installer copies this official installer to a temporary
folder and runs it silently when the "SDRplay API 3.15 + RSP driver" task is
selected:

    SDRplay_RSP_API-Windows-3.15.exe /VERYSILENT /SUPPRESSMSGBOXES /NORESTART /SP-

This installs the SDRplay API service (SDRplayAPIService), the 64-bit
sdrplay_api.dll (C:\Program Files\SDRplay\API\x64) and the signed WinUSB-based
RSP drivers for RSP1, RSP1A, RSP1B, RSP2, RSPduo, RSPdx and RSPdxR2.

License: the installer is distributed by SDRplay Limited; see SDRplay API
license terms in the installed documentation. SDR Scan bundles the original
installer without modifications.
