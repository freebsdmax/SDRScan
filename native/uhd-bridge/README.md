# sdrscan-uhd-bridge

Small C++ helper around Ettus/NI UHD for USRP B200mini receivers.

## Requirements

- UHD 4.x (or 3.15+) development files and runtime (`libuhd`, Boost, libusb).
- UHD FPGA images for the B200mini (`usrp_b200mini_fpga.bin` / the image
  package downloaded by `uhd_images_downloader.py`). Put them in `uhd-images`
  next to the bridge executable (the bridge sets `UHD_IMAGES_DIR` when that
  folder exists) or install them system-wide.
- Windows: WinUSB/libusb driver bound to the USRP (Zadig if UHD installer did
  not already bind it).
- Linux: `uhd-host`/`libuhd-dev` and the UHD udev rules.

## Build

```powershell
# Windows, from a UHD SDK/install location:
powershell -NoProfile -ExecutionPolicy Bypass -File tools\build_uhd_bridge.ps1 -UhdDir "C:\Program Files\UHD"
```

```bash
# Linux:
cmake -S native/uhd-bridge -B native/uhd-bridge/build -DCMAKE_BUILD_TYPE=Release
cmake --build native/uhd-bridge/build -j
```

The resulting binary is named `sdrscan-uhd-bridge.exe` on Windows and
`sdrscan-uhd-bridge` on Linux. `server/core/app/tuners/b200.py` looks for it
next to the server executable, in `vendor/windows-uhd`, in
`native/uhd-bridge/build`, or via `SDRSCAN_UHD_BRIDGE`.

If the bridge is missing, B200 discovery silently reports no devices and the
rest of the server keeps working normally.
