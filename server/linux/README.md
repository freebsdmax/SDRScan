# SDR Scan server - Linux

The server core is shared with the Windows/Android server; on Linux it can be
run headless (`./run.sh`, systemd) or controlled from the native GTK4 window
(`./run-gui.sh`, see «Server window (GTK4)» below).

## Install the SDR tools and Python dependencies

```bash
sudo apt install rtl-sdr python3-venv python3-pip
cd /path/to/sdrscan/server/linux
chmod +x install.sh run.sh run-mock.sh run-rtl.sh run-sdrplay.sh
./install.sh
```

SDRplay RSP receivers are supported through the native SDRplay API 3.x
(`libsdrplay_api.so`); install the official SDRplay API Linux package. The
automatic `auto` mode discovers both RTL-SDR and SDRplay receivers.

## Run with real SDR hardware (automatic, default)

```bash
./run.sh
```

`run.sh` uses the default `"backend": "auto"`: it starts one local `rtl_tcp`
per detected RTL-SDR (`-d 0`, `-d 1`, …, free local ports starting at
`rtl_tcp_port`) and opens every SDRplay RSP through the API. Two or more
receivers are combined into one wider stitched panorama (RTL-SDR slices use
90 % of the sample rate, SDRplay 92 %; slices overlap and are level-aligned).
One receiver handles VFO/audio/scanning/recording while all receivers feed the
spectrum and waterfall. The server falls back to the mock generator only when
no physical SDR is detected at all; if an RTL-SDR or SDRplay RSP is attached
but cannot be opened yet (busy, unavailable API, missing `rtl_tcp`), it
keeps the receiver in the waiting state and retries instead of silently
switching to demo. Set `SDRSCAN_AUTO_RTL=0` to skip RTL-SDR auto-start (for
example SDRplay-only).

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

## Run with the demo generator

```bash
./run-mock.sh
```

Open the native Linux client or enter the printed LAN IP and port (default
`47391`) in any client.

## Server window (GTK4)

The native server window mirrors the Windows server GUI (dark theme, rounded
cards, header logo/status, tabs «Сервер», «Сканування», «Пристрої»,
«Налаштування»):

- «Сервер» — start/stop buttons, current signal card, connected clients,
  client addresses and the journal in a two-column card layout;
- «Сканування» — scan state, profile view, ProScan import/export, clear list;
- «Пристрої» — automatically discovered SDRs with driver/status/role/panorama
  details;
- «Налаштування» — separate cards for network, signal source (explicit demo
  mode), RTL-SDR `rtl_tcp` port/gain/multi-overlap, recordings/data folders,
  and startup; saves `config.json` and login autostart.

```bash
sudo apt install python3-gi gir1.2-gtk-4.0    # or ./install-gui.sh
./install-gui.sh        # installs GTK4/PyGObject + desktop entry and icon
./run-gui.sh            # opens the window; starts the server automatically
./run-gui.sh --start    # starts the server immediately (used by autostart)
```

The window starts the same core (`core/app/main.py`) from `server/linux/.venv`
with the same `config.json`; do not run it at the same time as the headless
service on the same port. When the server is stopped, ProScan changes are
saved to `data/profile.json` and loaded on the next start; when running they
are applied through `POST /api/profile`. Window settings are kept in
`~/.config/sdrscan/server-gui.json`; login autostart creates
`~/.config/autostart/sdrscan-server-gui.desktop`. Details:
`sdrscan_server_gtk/README.md`.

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
rtl-sdr package and add your user to the `plugdev` group.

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
