# SDR Scan server - Windows

## Install

Run `Сервер\Windows\SDRScan-Server-Setup.exe`. The installer sets up the server,
the native GUI, `rtl_tcp` + Zadig and the SDRplay API/driver (Android/Linux have
their own packages in the distribution).

## Run with real SDR hardware (automatic, default)

1. RTL-SDR: install the WinUSB driver with Zadig (Bulk-In, Interface 0 →
   WinUSB). SDRplay RSP: no Zadig; the API/driver installer handles it.
   Fobos SDR (rev 2.x/3.x/4.x with agile firmware, USB `16d0:132e`): use
   WinUSB (Zadig or the official RigExpert Fobos driver); `libusb-1.0.dll` is
   already bundled with `rtl_tcp.exe` in the server folder, so no extra files
   are required. HackRF One (USB `1d50:6089`): install WinUSB with Zadig;
   `libhackrf.dll` is bundled in the server folder.
2. In SDR Scan Server → Налаштування make sure the single **"Демо-режим
   (емулятор)"** checkbox is unchecked (it is off by default). Real SDR detection
   is always automatic: the server finds every connected RTL-SDR, SDRplay RSP,
   Fobos SDR and HackRF One, starts one local `rtl_tcp.exe -d <index>` per RTL-SDR (base
   port + index, restarted if it exits), opens RSPs through the API, Fobos
   through libusb and HackRF through libhackrf, and combines two or more receivers into one wide stitched
   panorama.
3. The **"Пристрої"** tab lists every detected receiver with driver, state
   (working / waiting / error), what it is doing right now (VFO/demod/scanner or
   panorama slice), centre frequency, span and any error text.
4. Save and start the server → **▶ Запустити**. The log shows
   `auto: detected N RTL-SDR dongle(s)`, one `rtl_tcp` line per dongle,
   `connected to SDRplay API ...` for RSPs and `multi-SDR ready: ... span ...`
   for several receivers.

The demo (mock) receiver is used only when the "Демо-режим (емулятор)" checkbox
is checked or when no real SDR hardware is detected at all. If hardware is
detected but temporarily busy (for example an RSP is held by SDRuno or another
server), it is shown as "очікування" and retried — the server does **not**
silently switch to demo.

## Optional explicit modes (config.json only, no GUI checkboxes)

- External/manual `rtl_tcp`: set `"backend": "rtltcp"` (or
  `SDRSCAN_BACKEND=rtltcp`) and start `rtl_tcp.exe -a 127.0.0.1 -p 1234`
  manually; `rtl_tcp_host`/`rtl_tcp_port` point to it.
- SDRplay-only: set `"backend": "sdrplay"` (or `SDRSCAN_BACKEND=sdrplay` /
  `run-sdrplay.ps1`). `sdrplay_serial` (optional, default first RSP),
  `sdrplay_sample_rate` (2.0–3.2 MS/s, default 2.4 MS/s), `sdrplay_ppm`.
  Environment overrides: `SDRSCAN_SDRPLAY_SERIAL`,
  `SDRSCAN_SDRPLAY_SAMPLE_RATE`, `SDRSCAN_SDRPLAY_PPM`, `SDRSCAN_SDRPLAY_API`
  (path to `sdrplay_api.dll`).
- The server installer bundles the official SDRplay API 3.15 installer and runs
  it silently when the "SDRplay API 3.15 + RSP driver" task is selected
  (selected by default). It installs `SDRplayAPIService`, the RSP drivers and
  `C:\Program Files\SDRplay\API\x64\sdrplay_api.dll`.
- "Fobos SDR (libusb)" on the "Налаштування" tab: optional serial (blank =
  first receiver) and preferred sample rate (default 8 MS/s). The receiver is
  detected automatically by USB `16d0:132e` and opened directly through libusb.
- The client's RF gain slider/field is used for RTL-SDR, SDRplay, Fobos and
  HackRF: for Fobos the 0…50 dB range maps onto its LNA (0/16/33 dB) and VGA
  steps (2 dB), for HackRF onto LNA (8 dB steps, 0–40 dB) and VGA (2 dB steps,
  0–62 dB); the panorama/sample-rate menu shows the 8–50/64 MS/s Fobos
  choices or the 2–20 MS/s HackRF choices directly.
- Explicit HackRF backend: `"backend": "hackrf"` (`run-hackrf.ps1`),
  `hackrf_serial` (blank = first receiver), `hackrf_sample_rate` (2–20 MS/s,
  default 8 MS/s); environment `SDRSCAN_HACKRF_SERIAL`,
  `SDRSCAN_HACKRF_SAMPLE_RATE`, `SDRSCAN_HACKRF_LIB` (optional path to
  `libhackrf.dll`).

`auto` fields: `"backend": "auto"` (or `"mock"` for the demo checkbox),
`"auto_rtl_tcp": true`, `"rtl_tcp_port": 1234` (base port), `"rtl_tcp_exe": ""`
(auto-detect `rtl_tcp.exe` beside the server, in `vendor\windows-rtlsdr` or in
`PATH`). Environment overrides: `SDRSCAN_BACKEND=auto`, `SDRSCAN_AUTO_RTL=0|1`,
`SDRSCAN_RTL_TCP_EXE`. `GET /api/sdrs` lists every receiver, its role
(`active` / `panorama`), slice span and connection state; `/api/status` and
`state.json` include the same `devices` array (used by the "Пристрої" tab).
The receiver set is detected when the server starts; already listed receivers
reconnect automatically after a replug or after another program releases them.
The panorama width is dynamic: when a receiver disappears it is removed from
the stitched layout and the width shrinks (one remaining receiver shows its
full single-device span, e.g. 2.4 MHz); when it returns, `rtl_tcp` is restarted
if stuck and the receiver is added back, widening the panorama again without a
server restart. A new receiver plugged in after startup (RTL-SDR or SDRplay
RSP) is detected by a background watcher (poll every 2 s) and added to the
running panorama live; only a server started with no real SDR at all (demo
mode) needs a restart after the first receiver appears. Two-receiver overlap is
configurable with `"multi_overlap_percent"` (0–50, default 25): lower = wider
but centre VFO closer to tuner band edge; 0 % gives 4.32 MHz for 2×RTL 2.4 MS/s.
The Windows client retries a lost server connection every 5 seconds.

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
  `SDRSCAN_SDRPLAY_SAMPLE_RATE`, `SDRSCAN_SDRPLAY_PPM`, `SDRSCAN_SDRPLAY_API`,
  `SDRSCAN_FOBOS_SERIAL`, `SDRSCAN_FOBOS_SAMPLE_RATE`,
  `SDRSCAN_FOBOS_LIBUSB` (optional explicit path to `libusb-1.0.dll`),
  `SDRSCAN_HACKRF_SERIAL`, `SDRSCAN_HACKRF_SAMPLE_RATE`,
  `SDRSCAN_HACKRF_LIB` (optional explicit path to `libhackrf.dll`).

## Fobos SDR notes

- Supported boards: Fobos SDR rev 2.x/3.x (8–50 MS/s, 50 MHz–6 GHz) and rev 4.x
  / Fobos PRO (8–64 MS/s, 50 MHz–8.8 GHz), running the agile firmware
  (`bcdDevice 0x0101`). Stock firmware stays in the waiting state with a clear
  error message.
- The backend is built into the shared Python core and uses the bundled
  `libusb-1.0.dll` (no extra Python package). On Windows, install the WinUSB
  driver with Zadig (already in the Start menu) or the official RigExpert
  driver. On Linux install `libusb-1.0-0` and the `99-fobos-sdr.rules` udev
  rule from `server/linux/`.
- The **Огляд** menu on the Spectrum tab exposes the Fobos rates; the RF gain
  control maps 0–50 dB onto LNA (0/16/33 dB) and VGA (2 dB steps). Fobos agile has
  no hardware AGC, so **Авто** selects a high fixed gain (~49 dB: LNA +33 dB,
  VGA +16 dB).

## HackRF One notes

- Supported hardware: HackRF One (USB `1d50:6089`), 1 MHz–6 GHz, 2–20 MS/s,
  interleaved signed 8-bit IQ through `libhackrf.dll` (statically linked with
  libusb 1.0.27, no extra Python package). Install the WinUSB driver with
  Zadig before first use. On Linux install `libhackrf0` and copy
  `99-hackrf.rules` to `/etc/udev/rules.d/`.
- The **Огляд** menu exposes 2/4/8/10/12.5/16/20 MS/s. RF gain 0–50 dB maps
  onto LNA (0–40 dB in 8 dB steps) + VGA (0–62 dB in 2 dB steps); **Авто**
  uses LNA 24 dB + VGA 24 dB. Bias tee is off by default.
