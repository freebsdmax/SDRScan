# SDR Scan server - Windows

## Install

```powershell
cd D:\sdrscan\server\windows
powershell -ExecutionPolicy Bypass -File .\install.ps1
```

This creates `server\windows\.venv` and installs the Python packages.

## Run with the built-in demo signal generator (no hardware)

```powershell
powershell -ExecutionPolicy Bypass -File .\run-mock.ps1
```

Open the native client (`..\..\client\windows\publish\SdrScan.exe`) and enter
the IP and port the server printed at startup (default port `47391`).

## Run with a real RTL-SDR

1. Install the WinUSB driver for the dongle with [Zadig](https://zadig.akeo.ie/)
   (select the Bulk-In interface, driver "WinUSB").
2. Download the rtl-sdr binaries for Windows and put `rtl_tcp.exe` on `PATH`.
3. Start the server and rtl_tcp together:

```powershell
powershell -ExecutionPolicy Bypass -File .\run-rtl.ps1 -StartRtlTcp
```

Or start `rtl_tcp` yourself in another window:

```powershell
rtl_tcp.exe -a 0.0.0.0 -p 1234
powershell -ExecutionPolicy Bypass -File .\run-rtl.ps1
```

## Configure locally

```powershell
powershell -ExecutionPolicy Bypass -File .\configure.ps1
```

It edits `D:\sdrscan\server\config.json` (host, port, backend, rtl_tcp,
retention). Restart the server afterwards.

## Notes

- Windows Firewall will ask to allow Python on port 47391 - allow it for
  private networks so phones on the same Wi-Fi can connect.
- Local settings live in `D:\sdrscan\server\config.json`. Change them with
  `configure.ps1` (port, backend, rtl_tcp address, retention) and restart.
- The server keeps scanning and recording even when no client is connected
  (shadow mode). Recordings older than `SDRSCAN_RETENTION_HOURS` (72 by
  default) are deleted automatically.
- Environment variables: `SDRSCAN_BACKEND`, `SDRSCAN_PORT`,
  `SDRSCAN_RTL_TCP_HOST`, `SDRSCAN_RTL_TCP_PORT`, `SDRSCAN_DATA`.
