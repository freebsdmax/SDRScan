Ettus/NI UHD 4.11.0.0 Windows runtime for SDR Scan

Source: https://files.ettus.com/binaries/uhd/latest_release/Windows-11-x64/VS2022/
        uhd_4.11.0.0-release_Win64_VS2022.exe (SHA-256 verified)
        uhd.dll, libusb-1.0.dll, uhd_find_devices.exe, uhd_usrp_probe.exe,
        uhd_config_info.exe, uhd_image_loader.exe, share/uhd/images,
        share/uhd/usbdriver, MSVC runtime DLLs (app-local deployment).

Bundled images: usrp_b200mini_fpga.bin, usrp_b200_fw.hex (B200mini only).
USB driver: uhd-usbdriver/erllc_uhd_b200mini.inf + catalog. During setup
install-uhd-drivers.cmd runs `pnputil /add-driver <inf> /install` elevated,
which puts the signed driver into the machine driver store for all users.
The device binds automatically when plugged into USB 3.0.

sdrscan-uhd-bridge.exe is built from native/uhd-bridge (C++17, links uhd.lib)
and exposes the local control + sc16 IQ stream for server/core/app/tuners/b200.py.
UHD is licensed under GPL-3.0-or-later; see LICENSE-UHD.txt and
LICENSE-LIBUSB.txt. MSVC runtime DLLs are redistributed under the Visual
Studio redistributable terms.
