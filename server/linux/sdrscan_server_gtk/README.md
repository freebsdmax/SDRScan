# SDR Scan Server - Linux GTK4 window

Native GTK4 control window for the Linux server, matching the tabs of the
Windows server GUI and the Android server app. The dark card layout follows
the Windows server window: header with logo/status and update button, a
two-column Server tab (controls/signal/clients/addresses on the left, journal
on the right), a profile card on the Scan tab, a device card, and separate
settings cards for network, signal source, RTL-SDR/rtl_tcp, Fobos SDR
(serial/sample rate), recordings and startup.

Automatic mode discovers RTL-SDR (via rtl_tcp), SDRplay RSP (native API) and
RigExpert Fobos SDR rev 2.x/3.x/4.x with agile firmware (direct libusb).

- **Сервер** - start/stop the server core, live signal state (frequency, mode,
  RSSI, SNR), connected clients, server addresses and the server log.
- **Сканування** - read-only view of the active scan profile, ProScan import
  (CSV/HTML), ProScan export and clearing the profile. Changes are applied to
  the running server through `POST /api/profile`; when the server is stopped
  they are saved to `data/profile.json` and loaded on the next start.
- **Пристрої** - automatically discovered RTL-SDR / SDRplay RSP receivers with
  driver, status, role and panorama details.
- **Налаштування** - host/port, explicit demo mode, RTL-SDR `rtl_tcp` settings
  (base port, gain, multi-receiver overlap), retention, max recording length,
  data folder, IQ recordings folder, auto-start on application start and
  auto-start at login.

The window starts the bundled Rust core (`sdrscan-server-rust`) by default (or
falls back to the Python core `server/core/app/main.py` when Rust is missing /
selected in settings) with the
same `config.json`; it does not replace the headless `run.sh` / systemd
service. Only one of them should serve the same port at a time.

## Install and run

```bash
cd server/linux
chmod +x install-gui.sh run-gui.sh install.sh
./install.sh        # Python core venv + requirements (once)
./install-gui.sh    # apt/dnf/pacman: python3-gi, GTK4; desktop entry + icon
./run-gui.sh        # or cd sdrscan_server_gtk && ./run.sh
```

`run-gui.sh --start` starts the server immediately after opening the window
(used by the login autostart entry). Without the flag the server starts
automatically when "Запускати сервер при старті застосунку" is enabled
(default).

Requires `python3-gi` and `gir1.2-gtk-4.0` (Debian/Ubuntu),
`python3-gobject` and `gtk4` (Fedora), `python-gobject` and `gtk4` (Arch).
The GTK window uses the system `python3`; the server child process uses the
venv created by `server/linux/install.sh`.

## Files

- `~/.config/sdrscan/server-gui.json` - window settings (auto-start flag).
- `~/.config/autostart/sdrscan-server-gui.desktop` - optional login autostart.
- `config.json` next to the `server/` directory (or `SDRSCAN_CONFIG`) - server
  settings edited by the Налаштування tab.
