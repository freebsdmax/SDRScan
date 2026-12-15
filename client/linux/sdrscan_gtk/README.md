# SDR Scan client - Linux (GTK4)

Native GTK4 application. Uses GStreamer for playback, `websockets` for the
link to the server, and stores recordings under
`~/.local/share/sdrscan/recordings`.

## Install

```bash
cd client/linux/sdrscan_gtk
chmod +x install.sh run.sh
./install.sh
```

`install.sh` installs the GTK4/GStreamer bindings via apt, creates a venv
with `--system-site-packages` (so PyGObject is visible) and installs
`websockets` there.

## Run

```bash
./run.sh
```

Targets: Ubuntu 22.04+, Debian 12+, Fedora 39+ (package names differ on
Fedora: `gtk4`, `python3-gobject`, `gstreamer1-plugins-good`).

## Desktop entry

```bash
cp sdrscan.desktop ~/.local/share/applications/
```

Adjust `Exec=` to your install path.

## Notes

- Audio: 16 kHz mono PCM16 pushed into an `appsrc` pipeline.
- Recording: WAV files named `2026-12-13_14-35-22_PMR446.wav` (date, time,
  profile name or frequency).
- Recording: written by the client while connected; the server keeps a
  shadow copy. "Sync" downloads the gaps.
- "Видаляти з сервера після синхронізації" is **off by default**.
- "📂 Тека записів…" changes the save folder and remembers it in
  `~/.config/sdrscan/client.json`; the index stays in
  `~/.local/share/sdrscan/index.json`.
- The server is entered as two fields (IP/host and port, default `47391`);
  no `http://` is needed.
- This client was written on Windows and could not be executed in the
  development environment - test it on a real Linux desktop and report
  back with any GTK version issues.
