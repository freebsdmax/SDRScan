# SDR Scan Server — Linux (Qt 6 / PySide6)

Native Qt 6 Widgets control window for the Linux server (X11 and Wayland). It
is a feature-for-feature port of the GTK4 window in
[`../sdrscan_server_gtk/`](../sdrscan_server_gtk/) and reuses its pure-Python
helpers (`logic.py` from the GTK folder, `proscan.py` from `common/` or
`shared/`) as well as the same server core (`core/app/main.py`) and
`config.json`. The dark card layout follows the Windows server window and the
Qt Linux client palette. The window is frameless with a dark in-app title bar:
logo, the main tabs at the very top (like the Windows server GUI), centred
status, update button and minimize/maximize/close buttons.

- **Сервер** — start/stop the server core, live signal state (frequency, mode,
  RSSI, SNR), connected clients, server addresses and the journal.
- **Сканування** — single card like the Windows server: scan state on top,
  ProScan import (CSV/HTML) / export / clear buttons with the status text next
  to them, and the monospace profile view. Changes go to the running server
  through `POST /api/profile`; when the server is stopped they are saved to
  `data/profile.json` and loaded on the next start.
- **Пристрої** — automatically discovered RTL-SDR / SDRplay RSP / Fobos SDR /
  HackRF One receivers with driver, role, current activity, centre and span.
- **UVD-декодер** — UVD decoder state, message table and counters.
- **Налаштування** — two-column layout like the Windows server: left column
  «СЕРВЕР» (host/port, demo mode) and «RTL-SDR / RTL_TCP»; right column
  «ЗБЕРІГАННЯ» (retention, max recording length, data folder, IQ recordings
  folder) and «АВТОЗАПУСК» (start on window open, start at login); green
  «Зберегти налаштування» and «📂 Конфіг» buttons at the bottom. Fobos SDR /
  HackRF One serial and sample-rate keys stay in `config.json` and are not
  shown on this tab.

## Requirements

- Debian 12 (bookworm) or newer / Ubuntu 22.04+ (or a dnf/pacman distro)
- Python 3.10+
- PySide6 (Qt 6, installed as a pip wheel into this folder's `.venv`)
- The server core venv from `server/linux/install.sh` (`../.venv`) is separate
  and unchanged. The window launches `../sdrscan-server-rust` by default; if it
  is missing (or `server_engine` is `python`) it falls back to
  `../.venv/bin/python -m app.main` (`SDRSCAN_SERVER_PYTHON` overrides Python;
  `SDRSCAN_RUST_BIN` overrides the Rust binary path).

## Install and run

```bash
cd server/linux/sdrscan_server_qt
chmod +x install.sh run.sh
./install.sh        # apt/dnf/pacman Qt 6 libs, .venv + PySide6, icon + menu entry
./run.sh            # or ../run-gui.sh when the launcher points here
```

`run.sh --start` starts the server immediately after opening the window (used
by the login autostart entry). Without the flag the server starts automatically
when «Запускати сервер при старті застосунку» is enabled (default).

The older GTK4 window remains available as a fallback. Only one control window
and one server on the same port should run at a time.

## Settings and paths

- `~/.config/sdrscan/server-gui.json` — window settings (`auto_start` flag);
  override the folder with `SDRSCAN_GUI_HOME`.
- `~/.config/autostart/sdrscan-server-gui.desktop` — optional login autostart
  (`Exec="<...>/linux/run-gui.sh" --start`); override with `SDRSCAN_AUTOSTART`.
- `config.json` next to the `server/` directory (`sdrscan-server-linux/` in the
  tarball) or `SDRSCAN_CONFIG` — server settings edited by the
  «Налаштування» tab.
- `state.json` next to it or `SDRSCAN_STATE` — live server state read every
  second.
- `SDRSCAN_SERVER_PYTHON` — explicit Python interpreter for the server core.
- `SDRSCAN_RUST_BIN` — explicit path to `sdrscan-server-rust` (default engine is
  Rust; Python is used when the Rust binary is missing or `server_engine` is
  set to `python`).

## Files

- `main.py` — window, process management, state polling, ProScan workflow,
  update checker.
- `qt_theme.py` — palette and Qt stylesheet.
- `install.sh`, `run.sh`, `sdrscan-server-gui.desktop`, `sdrscan-server.png`.
