# SDR Scan client — Linux (Qt 6 / PySide6)

Native Qt 6 Widgets client for Linux (X11 and Wayland). Reuses the same
WebSocket/REST protocol as the Windows and Android clients.

## Requirements

- Debian 12 (bookworm) or newer / Ubuntu 22.04+
- Python 3.10+
- PySide6 (Qt 6, installs as a pip wheel with its own Qt/Wayland/XCB plugins)
- websockets, numpy

## Install

```bash
cd client/linux/sdrscan_qt
chmod +x install.sh run.sh
./install.sh
./run.sh
```

`install.sh` installs the minimal system libraries required by Qt 6
(`libegl1`, `libgl1`, `libxkbcommon*`, XCB/Wayland libraries), creates a local
`.venv` and installs `PySide6 websockets numpy` into it. No GStreamer or
PyGObject/GTK packages are needed.

After installation the app is available in the menu as **SDR Scan (Qt)**.

## Settings and paths

- `~/.config/sdrscan/client.json` — shared client settings (host, port,
  display settings, filter settings, recordings dir, etc.).
- `~/.local/share/sdrscan/recordings/` — local WAV recordings.
- `~/.local/share/sdrscan/index.json` — local recordings index.

## Features

- Frameless dark window with a WPF-like header: server host/port, connect,
  `online/offline`, `CPU · RAM · ↓ ↑` server monitor button (opens the Qt
  **«Диспетчер задач сервера»** window) and update check.
- **Сканер**: status card, scanning controls, profile editor with «Пошук по
  смузі» per frequency, wideband scan settings (channels, tile width %, nearest
  peak), «Пропущені частоти…» and «Фільтр запису…» dialogs, ProScan import/export.
- **Спектр**: spectrum + waterfall with draggable VFO / bandwidth / threshold
  lines, resizable spectrum/waterfall splitter, wheel zoom over waterfall and
  threshold adjustment over spectrum, frequency scale between the panes,
  scan-tile and active-channel overlays, channel filter window/order, audio
  filter checkbox, FPS setting, compact 118 px «ВИГЛЯД» side panel.
- **Пристрої** / **UVD-декодер**: receiver roles/rate selection and UVD status.
- **Аналіз записів**: WAV/IQ analysis, waveform + spectrogram with draggable
  splitter, compact 118 px display card and 268 px filter card, all audio filter
  checkboxes, noise profile capture, AGC, normalizer, 10-band EQ, filtered
  export, IQ file scan/demod/waterfall.

## Updates

The **⟳ Оновлення** button opens a dark dialog where you choose *what* to update
— **Клієнт** or the connected **Сервер** — and the release channel:
**Стабільний реліз** or **Бета (пререліз)**, with the latest version, status and
release notes for each channel.

- **Клієнт**: in an unpacked Linux release (`sdrscan-client-linux-qt/`) the
  client downloads `sdrscan-client-linux-qt.tar.gz`, verifies its SHA-256 when
  `SHA256-distrib.txt` is available, unpacks it over the installation (keeping
  `.venv` and user settings) and restarts itself. The release page button is
  available as a fallback (e.g. when running from a source checkout).
- **Сервер**: the client asks the connected server (`POST /api/update/start`)
  to update itself quietly in the background and follows `/api/update/status`
  until the server restarts with the new version — no remote login/SSH to the
  server is needed. On Linux the server replaces its files while preserving
  `config.json`, `.venv` and data; on Windows it runs the server installer with
  `/VERYSILENT` and restarts the server GUI. The server dialog requires a
  server version that supports `/api/update/*` (0.2.6b+; Python or Rust core).
- **Reinstall**: when the newest release of the selected channel equals the
  installed version, the dialog button changes from **Оновити** to
  **Перевстановити** and installs that same version over the current one
  (client tarball or server update request with the current version). User
  configuration, recordings and data are preserved; the server request is
  accepted only by an updated core that reports `reinstall: true` in
  `/api/update/check`.
