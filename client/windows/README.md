# SDR Scan client - Windows (C# / WPF)

Native Windows application. .NET 8, WPF, NAudio for playback and recording.

## Build

```powershell
cd D:\sdrscan\client\windows
powershell -ExecutionPolicy Bypass -File .\build.ps1
```

Result: `publish\SdrScan.exe`.

For development:

```powershell
dotnet run --project .\SdrScan.Wpf
```

Self-tests (no window):

```powershell
.\publish\SdrScan.exe --selftest http://127.0.0.1:47391   # network + audio + records
.\publish\SdrScan.exe --uicheck                          # XAML loads
```

## Features

- Connect to a server over WebSocket, REST for the archive.
- Live status: state, frequency, mode, RSSI, SNR.
- Start/stop scanning, manual tune, live audio.
- Scan profile editor: frequencies, ranges, modes, squelch, hang time.
- Server signal list with playback and WAV export.
- Local archive: automatic recording of every signal while connected,
  playback, delete, open folder.
- Sync: downloads recordings the server captured while the client was offline.

## Data

- Recordings: `%LOCALAPPDATA%\SdrScan\recordings\*.wav` + `index.json`.
- File names: `2026-12-13_14-35-22_PMR446.wav` (date_time_profile name) or
  `..._145.5000MHz.wav` when the frequency has no name.
- "Sync" downloads what the server recorded while the client was offline.
  "Видаляти з сервера після синхронізації" is **off by default**; enable it
  manually if you want the server copies removed.
- The save folder is chosen with "📂 Змінити" next to "Тека:" and remembered
  in the settings. The index stays in `%LOCALAPPDATA%\SdrScan\index.json`,
  so old recordings remain listed after changing the folder.
- Server URL is remembered in `%LOCALAPPDATA%\SdrScan\settings.json`.

## Notes

- Windows Firewall may ask to allow the client/server on the local network.
- If the server is on another machine, enter its LAN IP and port (default
  `47391`) in the two fields at the top; there is no need to type `http://`.
- Both fields are saved in `%LOCALAPPDATA%\SdrScan\settings.json` after a
  successful connection and restored on the next start.
- Live audio needs an output device; NAudio uses the default endpoint.
