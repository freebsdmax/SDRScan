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

## Window and tabs

The dark GTK4 window mirrors the Windows client: header with the same app icon
and logo, tabs (**Сканер**, **Спектр**, **Пристрої**, **UVD-декодер**,
**Аналіз записів**), server host/port fields, connect button, online/offline
indicator, server monitor (`CPU · RAM · ↓ ↑`; click opens the GTK server Task
Manager) and the update button. Dialogs for ignored frequencies and the
recording filter, the spectrum/waterfall splitter, draggable VFO/bandwidth/
threshold lines, mouse-wheel zoom/threshold, scan-tile overlay and the compact
Windows-style Analysis tab with waveform/spectrogram splitter are included.

- **Сканер** - scan state card, frequency/mode, RSSI/SNR bars, decoder status
  (P25/DMR/NXDN), `▶ Сканувати`/`■ Стоп`, `Live` audio, manual tuning with
  kHz step and up/down buttons, mode, `Налаштувати`, `● Запис` manual
  recording. The collapsible `▸ Налаштування частот` button opens the
  **Профіль сканування** panel (frequency/range rows, mode, name, add/remove,
  ProScan import/export, clear list, squelch/min signal/hang/max recording,
  per-mode bandwidths, `Застосувати`) in place of the recordings area. When
  collapsed, the two recording cards are shown: **ЗАПИСИ (СЕРВЕР)** and
  **ЛОКАЛЬНІ ЗАПИСИ** with sync (optional delete-from-server after sync,
  off by default), recordings folder chooser, play/pause, save server
  recording, open folder, delete and clear local.
- **Спектр** - compact tuning toolbar (frequency, step, mode, bandwidth,
  `Налаштувати`, `Live`, `● Записати IQ`, FFT, `Огляд` span/overlap menu),
  panorama + waterfall with click/drag tuning and hover readout, status/hint
  rows, and a full-height right **ВИГЛЯД** panel with vertical Zoom,
  Contrast, Offset and RF gain controls, averaging, noise flattening,
  Auto/Reset and the SNR threshold stepper. With a connected server the
  `Огляд` menu offers sample rates or multi-RX overlap (0/10/25/50 %). For a
  connected RigExpert Fobos SDR the menu offers its hardware rates
  8/10/12.5/16/20/25/32/40/50/64 MS/s (as supported by the board revision) and
  manual tuning accepts up to 9 GHz.
- **Аналіз записів** - top rows for `Відкрити WAV…`/recent local recording and
  `Відкрити IQ…`/saved IQ recording, `Керувати…` and `Папка IQ…`, IQ
  format/rate/center fields, `Сканувати файл`, and demodulation controls. The
  left area shows waveform, spectrogram, info, click/drag cursor,
  playback/stop, FFT and seek; the full-height right **ВИГЛЯД** panel holds
  Zoom/Contrast/Offset/Volume, averaging, noise flattening and Auto/Reset.
  With a connected server an opened IQ file is uploaded and analysed there;
  without a connection it is analysed locally with NumPy (`python3-numpy`).
- Window styling follows the Windows apps: dark cards with rounded borders,
  green accent, pill status badges, dark tables/list boxes and styled
  scrollbars. `install.sh` installs/serves the GTK4, GStreamer, PyGObject,
  NumPy and `websockets` dependencies as before.

## Paths and settings

- `~/.local/share/sdrscan/recordings/` - local WAV recordings (default).
- `~/.local/share/sdrscan/index.json` - local recordings index.
- `~/.config/sdrscan/client.json` - client settings: `host`, `port`,
  `recordings_dir`, `delete_after_sync`, `step_khz`, `analysis_loop`,
  `live_filter` and `audio_filter` (analysis playback filters).
- The Spectrum tab has a **Фільтр звуку** dropdown for live playback (default
  **Вимкнено**): **Очищення мовлення (як в аналізі)** (HP 120 Hz, LP 3700 Hz,
  adaptive STFT gate 60 %, soft limiter), **Користувацький…** (opens a dark
  dialog with HP/LP, notch 50/60 Hz, tone notch, de-click, STFT gate strength,
  AGC and 10-band EQ; every change is applied live without an Apply button and
  saved in `live_filter_custom`; the default custom preset is neutral, so
  selecting it changes nothing until configured) plus voice/air/FM presets.
  Filtering runs in `live_filter.py` only on live client playback; server
  recordings and scanning are unaffected. Defaults match the offline
  cleaning of test recordings: HP 120 Hz, LP 3700 Hz, STFT noise gate 60 %
  (alpha 2.2, gain floor 0.06) and peak normalization to -1 dBFS; de-click,
  notches, AGC and 10-band EQ are off. The **ФІЛЬТРИ ЗВУКУ** panel offers
  bypass A/B, band presets, HP/LP, 50/60 Hz + harmonics and narrow tone notch,
  de-click, noise gate with captured noise profile from a selection,
  AGC/limiter, peak normalization, 10-band EQ, clip indicator, before/after
  spectrum and **Експорт копії…** (`*_filtered.wav`). Auto noise profile
  ignores digital-silence/DC frames, so leading/trailing zeros in a recording
  do not disable the gate. The **🔁 По колу** button repeats playback until
  stopped.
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
