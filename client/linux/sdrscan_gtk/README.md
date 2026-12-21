# SDR Scan client - Linux (GTK4)

Native GTK4 application for Linux with the same feature set as the Windows
client (scanner, spectrum, offline analysis, ProScan, IQ recordings).

## Install

```bash
cd client/linux/sdrscan_gtk
chmod +x install.sh run.sh
./install.sh
```

`install.sh` installs the GTK4/GStreamer/PyGObject packages via apt
(`python3-gi`, `python3-numpy`, `gir1.2-gtk-4.0`,
`gir1.2-gst-plugins-base-1.0`, `gstreamer1.0-plugins-base/good/bad`), creates
a venv with `--system-site-packages` (so PyGObject and NumPy are visible) and
installs `websockets` there.

Fedora package names: `python3-gobject`, `gtk4`, `python3-numpy`,
`gstreamer1-plugins-base`, `gstreamer1-plugins-good`,
`gstreamer1-plugins-bad-free`.

## Run

```bash
./run.sh
```

Targets: Ubuntu 22.04+, Debian 12+, Fedora 39+.

## Tabs and features

- **Сканер** - scan state, frequency/mode, RSSI/SNR bars, decoder status
  (P25/DMR/NXDN), `Сканувати`/`Стоп`, `Live` audio, manual tuning with step
  up/down (kHz step is remembered), `● Запис` manual recording, latest server
  signals with play/pause/save.
- **Спектр** - live panorama + waterfall, own tuning row (frequency, step,
  mode, bandwidth kHz, tune), `Live`, `● Запис IQ` (start/stop server-side raw
  IQ recording), FFT, span/overlap menu, averaging, noise flattening,
  contrast/offset/zoom/RF gain, SNR threshold, VFO/passband/threshold
  overlays, frequency scale, click and drag tuning, hover frequency readout.
- **Аналіз записів** - local WAV files: waveform, spectrogram, zoom,
  contrast, offset, volume, FFT size, click/drag cursor, playback/stop. IQ
  files and saved IQ recordings: panorama + waterfall, VFO/passband/time
  cursor, Zoom/Contrast/Offset/Volume, FFT and average/flatten, demodulation
  (AM/NFM/WFM/USB/LSB) with streaming playback, seek, file scan with signal
  list, IQ recording manager (delete selected/all), server IQ folder.
  With a connected server an opened IQ file is uploaded to the server and
  analysed there; without a connection it is analysed locally with NumPy
  (`python3-numpy`).
- **Профіль** - profile editor (frequency/range rows, mode, name, enable),
  add/remove rows, ProScan import (CSV/HTML, duplicates skipped), ProScan
  export (CSV/HTML, ranges expanded), clear list, squelch/min signal/hang/max
  recording seconds, per-mode demodulator bandwidth fields (0.5-250 kHz);
  Apply sends the profile and all bandwidths to the server.
- **Записи** - server recordings and local WAV recordings, sync with optional
  delete-from-server after sync (off by default), recordings folder chooser,
  play/pause, save server recording to file, open folder, delete selected,
  clear local (with confirmation).

## Paths and settings

- `~/.local/share/sdrscan/recordings/` - local WAV recordings (default).
- `~/.local/share/sdrscan/index.json` - local recordings index.
- `~/.config/sdrscan/client.json` - client settings: `host`, `port`,
  `recordings_dir`, `delete_after_sync`, `step_khz`.
- Desktop entry: `cp sdrscan.desktop ~/.local/share/applications/` and adjust
  `Exec=` to your install path.

## Notes

- Audio is 16 kHz mono PCM16; live audio is pushed into a GStreamer `appsrc`
  pipeline, WAV files are played with `playbin`.
- Local recordings are written by the client while connected; the server
  keeps its own copy. Sync downloads the gaps and can optionally delete the
  server copies.
- The server is entered as two fields (IP/host and port, default `47391`);
  no `http://` is needed.
- Automatic reconnect every 5 s, 5 s connect timeout, 10 s WebSocket
  keep-alive.
- IQ recordings are stored on the server (folder is shown/changed with
  `Тека IQ`); opening a saved IQ recording never deletes the recording file.
