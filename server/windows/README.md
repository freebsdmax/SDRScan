# SDR Scan server - Windows

## Install

Run `Сервер\Windows\SDRScan-Server-Setup.exe`. The installer sets up the server,
the native GUI, `rtl_tcp` + Zadig and the SDRplay API/driver (Android/Linux have
their own packages in the distribution).

## Run with a real RTL-SDR

1. Install the WinUSB driver for the dongle with Zadig (select the Bulk-In
   interface, driver "WinUSB").
2. In SDR Scan Server → Налаштування leave "SDRplay RSP" unchecked and
   "Запускати rtl_tcp автоматично" enabled (or start `rtl_tcp.exe -a 127.0.0.1 -p 1234`
   manually).
3. Start the server → **▶ Запустити**.

## Run with a real SDRplay RSP

1. The server installer includes the official SDRplay API 3.15 installer and
   runs it silently when the "SDRplay API 3.15 + RSP driver" task is selected
   (selected by default). It installs `SDRplayAPIService`, the RSP drivers and
   `C:\Program Files\SDRplay\API\x64\sdrplay_api.dll`.
2. Plug in the RSP (no Zadig/WinUSB replacement needed for SDRplay — the SDRplay
   driver is installed by the API installer).
3. In SDR Scan Server → Налаштування check **SDRplay RSP (native API)** and
   uncheck "Режим емулятора (mock)"; uncheck "Запускати rtl_tcp автоматично"
   (it is disabled automatically in SDRplay mode). Save and start the server.
4. The server log should show `connected to SDRplay API` and `SDRplay RSP ...`.

`config.json` fields: `"backend": "sdrplay"`, optional `"sdrplay_serial"`,
`"sdrplay_sample_rate"` (2.0–3.2 MS/s, default 2.4 MS/s), `"sdrplay_ppm"`.
Environment overrides: `SDRSCAN_BACKEND=sdrplay`,
`SDRSCAN_SDRPLAY_SERIAL`, `SDRSCAN_SDRPLAY_SAMPLE_RATE`, `SDRSCAN_SDRPLAY_PPM`,
`SDRSCAN_SDRPLAY_API` (path to `sdrplay_api.dll`).
The client's RF gain slider/field is used for SDRplay too (`auto` = AGC,
0…50 dB maps to SDRplay gain reduction).

## Run with the built-in demo signal generator (no hardware)

Set `SDRSCAN_BACKEND=mock` or check "Режим емулятора (mock)" in the server GUI;
or set `"backend": "mock"` in `config.json`.

## Configure locally

Edit `server/config.json` (or the installed
`%LOCALAPPDATA%\SdrScan\config.json` when running the installed server) and
restart. The server GUI writes this file from the "Налаштування" tab.

## Notes

- Windows Firewall will ask to allow Python on port 47391 (or the installer adds
  the rule) - allow it for private networks so phones on the same Wi-Fi can connect.
- The server keeps scanning and recording even when no client is connected
  (shadow mode). Recordings older than `SDRSCAN_RETENTION_HOURS` (72 by default)
  are deleted automatically.
- Environment variables: `SDRSCAN_BACKEND`, `SDRSCAN_PORT`,
  `SDRSCAN_RTL_TCP_HOST`, `SDRSCAN_RTL_TCP_PORT`, `SDRSCAN_DATA`,
  `SDRSCAN_SDRPLAY_SERIAL`, `SDRSCAN_SDRPLAY_SAMPLE_RATE`.
