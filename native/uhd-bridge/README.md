# sdrscan-uhd-bridge

Small C++ helper around Ettus/NI UHD for USRP B200mini receivers.

## Requirements

- UHD 4.x (or 3.15+) development files and runtime. On Windows the official
  UHD 4.11 installer puts headers + `lib/uhd.lib` in `C:\Program Files\UHD`;
  compile also needs Boost headers (set `BOOST_ROOT`).
- UHD FPGA images for the B200mini (`usrp_b200mini_fpga.bin` + `usrp_b200_fw.hex`).
  Put them in `uhd-images` next to the bridge executable (the bridge sets
  `UHD_IMAGES_DIR` when that folder exists) or install them system-wide.
- Windows: WinUSB/libusb driver bound to the USRP. The SDR Scan Windows installer
  already bundles the UHD runtime, images, signed INF driver and a prebuilt
  `sdrscan-uhd-bridge.exe`.
- Linux: `uhd-host`/`libuhd-dev`, `libboost-dev` and the UHD udev rules.

## Build

```powershell
# Windows (UHD installed to default location, Boost headers unpacked anywhere):
$env:BOOST_ROOT = "C:\path\to\boost_1_85_0"
powershell -NoProfile -ExecutionPolicy Bypass -File tools\build_uhd_bridge.ps1 -UhdDir "C:\Program Files\UHD"
```

```bash
# Linux:
cmake -S native/uhd-bridge -B native/uhd-bridge/build -DCMAKE_BUILD_TYPE=Release
cmake --build native/uhd-bridge/build -j
```

The build produces two artifacts: the legacy helper process
`sdrscan-uhd-bridge.exe` / `sdrscan-uhd-bridge` and the in-process shared
library `sdrscan-uhd.dll` / `sdrscan-uhd.so` (the Rust core prefers the
library: no bridge process, no loopback TCP, UHD writes directly into the
server's buffers; SDR++ `usrp_source`-style). Both are searched next to the
executable, in `vendor/windows-uhd`, in `bin`, in `native/uhd-bridge/build`,
or via `SDRSCAN_UHD_LIBRARY` / `SDRSCAN_UHD_BRIDGE`. Set
`SDRSCAN_UHD_NATIVE=0` (or `SDRSCAN_UHD_BRIDGE=<path>`) to force the old
bridge process.

If both artifacts are missing, B200 discovery silently reports no devices and
the rest of the server keeps working normally.

## USB disconnect / reconnect

The Rust core keeps running when the B200 is unplugged: the slot stays in the
"disconnected, retrying" state and reopens the same serial once the receiver
appears again. The in-process library marks a session as abandoned on USB
loss and intentionally leaks its libuhd objects instead of running their
destructors against a dead WinUSB handle (which can fail-fast the whole
process with `0xC0000409`); a fresh session is created after replug. Long
`recv()` stalls with no samples for >2 s are treated as device loss too,
because libuhd's USB task loop may exit silently after an unplug and then only
return `TIMEOUT`.
