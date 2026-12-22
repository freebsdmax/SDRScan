Third-party Windows binaries bundled with the SDR Scan Server installer
=======================================================================

libhackrf.dll
    Windows x64 build of libhackrf (HackRF host library, source release
    2026.01.3) linked statically with libusb 1.0.27 and a minimal Win32
    pthread shim.  Built from the sources in android-usb/src/hackrf and
    android-usb/src/libusb-1.0.27 with tools/build_hackrf_windows.ps1.
    libhackrf is distributed under the BSD 3-clause licence; libusb under
    the GNU LGPL v2.1.
    Source: https://github.com/greatscottgadgets/hackrf
            https://github.com/libusb/libusb

For HackRF One (USB 1d50:6089) on Windows, bind the device to WinUSB with
Zadig (or install the official HackRF driver); the server then opens it via
libhackrf without rtl_tcp.
