# SDR Scan server - Windows

## Install

Run `Сервер\Windows\SDRScan-Server-Setup.exe`. The installer sets up the server,
the native GUI, `rtl_tcp` + Zadig and the SDRplay API/driver (Android/Linux have
their own packages in the distribution).

## Run with real SDR hardware (automatic, default)

1. RTL-SDR: install the WinUSB driver with Zadig (Bulk-In, Interface 0 →
   WinUSB). SDRplay RSP: no Zadig; the API/driver installer handles it.
2. In SDR Scan Server → Налаштування leave **both** "Режим емулятора (mock)"
   and "Лише SDRplay RSP (native API)" unchecked. `auto` is then used: the
   server finds every connected RTL-SDR and SDRplay RSP, starts one local
   `rtl_tcp.exe -d <index>` per RTL-SDR (base port + index, restarted if it
   exits) and combines two or more receivers into one wide stitched panorama.
3. Keep "Автоматично запускати rtl_tcp для кожного RTL-SDR" enabled when
   RTL-SDR dongles are present. Save and start the server → **▶ Запустити**.
4. The log shows `auto: detected N RTL-SDR dongle(s)`, one `rtl_tcp` line per
   dongle, `connected to SDRplay API ...` for RSPs and
   `multi-SDR ready: ... span ...` for several receivers.

## Run with a single receiver (optional explicit modes)

- RTL-SDR only, external `rtl_tcp`: set `"backend": "rtltcp"` (or
  `SDRSCAN_BACKEND=rtltcp`) and start `rtl_tcp.exe -a 127.0.0.1 -p 1234`
  manually; `rtl_tcp_host`/`rtl_tcp_port` point to it.
- SDRplay RSP only: check **Лише SDRplay RSP (native API)** in the GUI or set
  `"backend": "sdrplay"`. `sdrplay_serial` (optional, default first RSP),
  `sdrplay_sample_rate` (2.0–3.2 MS/s, default 2.4 MS/s), `sdrplay_ppm`.
  Environment overrides: `SDRSCAN_BACKEND=sdrplay`,
  `SDRSCAN_SDRPLAY_SERIAL`, `SDRSCAN_SDRPLAY_SAMPLE_RATE`,
  `SDRSCAN_SDRPLAY_PPM`, `SDRSCAN_SDRPLAY_API` (path to `sdrplay_api.dll`).
- The server installer bundles the official SDRplay API 3.15 installer and runs
  it silently when the "SDRplay API 3.15 + RSP driver" task is selected
  (selected by default). It installs `SDRplayAPIService`, the RSP drivers and
  `C:\Program Files\SDRplay\API\x64\sdrplay_api.dll`.
- The client's RF gain slider/field is used for both backends (`auto` = AGC for
  SDRplay, 0…50 dB maps to SDRplay gain reduction).

`auto` fields: `"backend": "auto"`, `"auto_rtl_tcp": true`,
`"rtl_tcp_port": 1234` (base port), `"rtl_tcp_exe": ""` (auto-detect
`rtl_tcp.exe` beside the server, in `vendor\windows-rtlsdr` or in `PATH`).
Environment overrides: `SDRSCAN_BACKEND=auto`, `SDRSCAN_AUTO_RTL=0|1`,
`SDRSCAN_RTL_TCP_EXE`. `GET /api/sdrs` lists every receiver, its role
(`active` / `panorama`), slice span and connection state. The receiver set is
detected when the server starts; already listed receivers reconnect
automatically after a replug.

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
- Environment variables: `SDRSCAN_BACKEND`, `SDRSCAN_AUTO_RTL`,
  `SDRSCAN_RTL_TCP_EXE`, `SDRSCAN_PORT`, `SDRSCAN_RTL_TCP_HOST`,
  `SDRSCAN_RTL_TCP_PORT`, `SDRSCAN_DATA`, `SDRSCAN_SDRPLAY_SERIAL`,
  `SDRSCAN_SDRPLAY_SAMPLE_RATE`, `SDRSCAN_SDRPLAY_PPM`, `SDRSCAN_SDRPLAY_API`.
