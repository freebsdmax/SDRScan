# SDR Scan server - Linux

The server core is shared with the Windows/Android server; on Linux it can be
run headless (`./run.sh`, systemd) or controlled from the native Qt 6 window
(`./run-gui.sh`, see «Server window (Qt 6)» below; the legacy GTK4 window is
still available with `SDRSCAN_SERVER_GUI=gtk` / `--gtk`). **Rust is the default
engine** when the bundled `sdrscan-server-rust` binary is present; `./run.sh`,
the Qt/GTK server windows and the systemd unit prefer it and fall back to the
Python core only if the binary is missing. Use `./run-python.sh` (or
`SDRSCAN_SERVER_ENGINE=python ./run.sh`) for explicit Python.

## Install the SDR tools and Python dependencies

```bash
sudo apt install rtl-sdr libusb-1.0-0 libhackrf0 python3-venv python3-pip
cd /path/to/sdrscan/server/linux
chmod +x install.sh run.sh run-python.sh run-rust.sh run-mock.sh run-rtl.sh run-sdrplay.sh run-fobos.sh run-hackrf.sh run-b200.sh
./install.sh
```

USRP B200mini on Linux needs the system UHD runtime (`libuhd`, e.g. `uhd-host` /
`libuhd-dev` on Ubuntu/Debian) and the bundled in-process module
`bin/sdrscan-uhd.so`; USB access is granted by UHD's udev rules
(`/usr/lib/udev/rules.d/52-uhd.rules` from `uhd-host`). No separate bridge
process is used — both Rust and Python cores load the module directly.

RTL-SDR receivers are served through local `rtl_tcp` processes; SDRplay RSP
receivers are supported through the native SDRplay API 3.x
(`libsdrplay_api.so`); RigExpert Fobos SDR (hw rev 2.x/3.x/4.x with the agile
firmware, USB `16d0:132e`) is opened directly through `libusb-1.0`. Install
the SDRplay API Linux package for RSPs. For Fobos, install `libusb-1.0-0` and
copy the udev rule once so a normal user can open the receiver. HackRF One
(USB `1d50:6089`, 1–6000 MHz, 2–20 MS/s) uses `libhackrf0`; copy
`99-hackrf.rules` as well:

```bash
sudo cp 99-fobos-sdr.rules 99-hackrf.rules /etc/udev/rules.d/
sudo udevadm control --reload-rules && sudo udevadm trigger
```

The automatic `auto` mode discovers RTL-SDR, SDRplay, Fobos, HackRF and USRP
B200mini receivers.

## Run with real SDR hardware (automatic, default)

```bash
./run.sh              # Rust engine by default (falls back to Python only if absent)
./run-python.sh       # explicit Python engine
```

`run.sh` uses the default `"backend": "auto"`: it starts one local `rtl_tcp`
per detected RTL-SDR (`-d 0`, `-d 1`, …, free local ports starting at
`rtl_tcp_port`), opens every SDRplay RSP through the API, every Fobos SDR
through libusb and every HackRF One through libhackrf. Two or more receivers are combined into one wider stitched
panorama (RTL-SDR slices use 90 % of the sample rate, SDRplay/Fobos 92 %,
HackRF 90 %; slices overlap and are level-aligned). One receiver handles VFO/audio/
scanning/recording while all receivers feed the spectrum and waterfall. The
server falls back to the mock generator only when no physical SDR is detected
at all; if an RTL-SDR, SDRplay RSP, Fobos SDR or HackRF is attached but cannot be
opened yet (busy, unavailable API, missing `rtl_tcp`, missing permissions or
stock firmware), it keeps the receiver in the waiting state and retries
instead of silently switching to demo. Set `SDRSCAN_AUTO_RTL=0` to skip
RTL-SDR auto-start (for example SDRplay-only).

## Explicit single-receiver modes (optional)

RTL-SDR through an external `rtl_tcp`:

```bash
rtl_tcp -a 127.0.0.1 -p 1234 &
./run-rtl.sh
```

Or point at `rtl_tcp` on another machine:

```bash
SDRSCAN_BACKEND=rtltcp SDRSCAN_RTL_TCP_HOST=192.168.1.50 ./run-rtl.sh
```

SDRplay RSP only: `./run-sdrplay.sh`.

Fobos SDR only: `./run-fobos.sh` (or `SDRSCAN_BACKEND=fobos`). Optional
`fobos_serial` (default first receiver) and `fobos_sample_rate` (default
8 MS/s; rev 2/3: 8, 10, 12.5, 16, 20, 25, 32, 40, 50 MS/s; rev 4: 8–64 MS/s
with tuning up to 8.8 GHz). Environment overrides:
`SDRSCAN_FOBOS_SERIAL`, `SDRSCAN_FOBOS_SAMPLE_RATE`,
`SDRSCAN_FOBOS_LIBUSB`. Fobos requires the agile firmware (bcdDevice `0x0101`);
stock firmware is reported as waiting with an explanatory error.

HackRF One only: `./run-hackrf.sh` (or `SDRSCAN_BACKEND=hackrf`). Optional
`hackrf_serial` (default first receiver) and `hackrf_sample_rate` (default
8 MS/s; 2-20 MS/s: 2, 4, 8, 10, 12.5, 16, 20). Environment overrides:
`SDRSCAN_HACKRF_SERIAL`, `SDRSCAN_HACKRF_SAMPLE_RATE`, `SDRSCAN_HACKRF_LIB`.

USRP B200mini only: `./run-b200.sh` (or `SDRSCAN_BACKEND=b200`). Optional
`b200_serial` (default first receiver), `b200_sample_rate` (1-56 MS/s, default
8 MS/s), `b200_antenna` (`TX/RX` or `RX2`), `b200_args` / `b200_wire_format`
(`sc16`, `sc12`, `sc8`). If the receiver is unplugged the server core stays
running and reopens the same serial after reconnect.

## Run with the demo generator

```bash
./run-mock.sh
```

Open the native Linux client or enter the printed LAN IP and port (default
`47391`) in any client.

## Server window (Qt 6 / PySide6)

The native server window mirrors the Windows server GUI (dark theme, rounded
cards, header logo/status, tabs «Сервер», «Сканування», «Пристрої»,
«UVD-декодер», «Налаштування»). The main version is built with PySide6 / Qt 6
Widgets (X11 and Wayland, no GTK/PyGObject dependency); the GTK4 window from
`sdrscan_server_gtk/` stays as a fallback:

- «Сервер» — start/stop buttons, current signal card, connected clients,
  client addresses and the journal in a two-column card layout;
- «Сканування» — scan state, profile view, ProScan import/export, clear list;
- «Пристрої» — automatically discovered SDRs (RTL-SDR, SDRplay RSP, Fobos SDR,
  HackRF One) with driver/status/role/panorama details;
- «UVD-декодер» — decoder status and decoded messages;
- «Налаштування» — separate cards for network, signal source (explicit demo
  mode), RTL-SDR `rtl_tcp` port/gain/multi-overlap, Fobos serial/sample rate,
  HackRF serial/sample rate, recordings/data folders, and startup; saves
  `config.json` and login autostart.

```bash
./install-gui.sh        # Qt 6: system Qt libs + local .venv (PySide6) + desktop entry/icon
./run-gui.sh            # opens the Qt window; starts the server automatically
./run-gui.sh --start    # starts the server immediately (used by autostart)
# legacy GTK4 fallback:
./install-gui.sh --gtk && SDRSCAN_SERVER_GUI=gtk ./run-gui.sh
```

The window starts the Rust core (`sdrscan-server-rust`) by default, or the Python core (`core/app/main.py` from `server/linux/.venv`) when Rust is unavailable / selected in settings,
with the same `config.json`; do not run it at the same time as the headless
service on the same port. When the server is stopped, ProScan changes are
saved to `data/profile.json` and loaded on the next start; when running they
are applied through `POST /api/profile`. Window settings are kept in
`~/.config/sdrscan/server-gui.json`; login autostart creates
`~/.config/autostart/sdrscan-server-gui.desktop`. Details:
`sdrscan_server_qt/README.md` (and `sdrscan_server_gtk/README.md` for the
fallback).

## Configure locally

```bash
./configure.sh
```

Edits `server/config.json` (host, port, backend, rtl_tcp, retention).
Restart the service afterwards.

## Run as a service

Copy `sdrscan.service` to `/etc/systemd/system/`, adjust `User` and the paths,
then:

```bash
sudo systemctl daemon-reload
sudo systemctl enable --now sdrscan
journalctl -u sdrscan -f
```

## udev permissions (optional)

If `rtl_tcp` needs root to access the dongle, add the udev rule from the
rtl-sdr package and add your user to the `plugdev` group. For Fobos SDR use
`99-fobos-sdr.rules` from this folder, for HackRF One `99-hackrf.rules`
(both grant access via `uaccess`).

## Notes

- The server keeps scanning and recording without clients (shadow mode).
- Recordings older than `SDRSCAN_RETENTION_HOURS` (default 72) are purged.
- By default settings are read from `config.json` next to the `server/`
  directory (override with `SDRSCAN_CONFIG`), data lives in `data/` next to
  `server/` (override with `SDRSCAN_DATA` or `"data_dir"` in config), and
  the temporary state is `state.json` in the same place (override with
  `SDRSCAN_STATE`). `./configure.sh` edits `server/config.json`; in the
  release tarball `server/config.json` is placed at the top level as
  `config.json`.
