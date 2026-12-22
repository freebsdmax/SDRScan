# SDR Scan server - Android (Termux)

Android is supported as a **best-effort** server host. The recommended server on
Android is the native APK (`Сервер\Android\SdrScan-Server.apk`), which bundles
librtlsdr, libusb (Fobos SDR), libhackrf (HackRF One), SDRplay API and DSD-FME and needs neither Termux
nor root. This document covers the Termux fallback; PC or Raspberry Pi is still
the recommended place for the server. Typical limits: battery/thermal
throttling, USB OTG power, and aggressive Android background killing.

## 1. Install Termux

Install Termux from F-Droid (the Play Store build is outdated and broken for
this use case).

## 2. Install the server

```bash
cd /sdcard/sdrscan/server/android      # or wherever you copied the project
chmod +x *.sh
./install-termux.sh
```

## 3. Keep it alive

```bash
termux-wake-lock
```

Also open Android Settings -> Apps -> Termux -> Battery -> "Unrestricted".
Some vendors (Xiaomi, Samsung) need an extra "Autostart" permission.

## 4. Run the demo

```bash
./run-mock.sh
```

Open the native client on another device and enter the phone IP and the port
from `server/config.json` (default `47391`).

## 5. Connect a real RTL-SDR dongle

Termux ships a patched libusb that can hand USB devices to native programs:

```bash
termux-usb -l                       # list USB devices
termux-usb -r -e rtl_tcp            # grant access and start rtl_tcp
```

In another Termux session:

```bash
SDRSCAN_BACKEND=rtltcp ./run.sh
```

Notes:

- Use a USB-C OTG adapter. Bus-powered dongles may brown out on phones -
  an OTG Y-cable with external power is more reliable.
- If `termux-usb` reports "permission denied", re-run it and confirm the
  Android USB permission dialog.
- Only one process can own the dongle at a time.

## 5b. RigExpert Fobos SDR

On the **native Android APK** Fobos SDR works through OTG: the Kotlin USB layer
opens the receiver and passes its fd in `FOBOS_USB_FD` to the bundled
`libfobosusb.so` (libusb 1.0.27), and the Python core runs the same agile
protocol and async DSP as on Windows/Linux. Only one Fobos receiver at a time is
supported; rev 2.x/3.x (8-50 MS/s) and 4.x/Fobos PRO (8-64 MS/s) need agile
firmware (`bcdDevice 0x0101`). The native Fobos path has not yet been verified
on a physical Android phone.

Termux remains an experimental fallback for Fobos. Install the libusb package
and start the server under `termux-usb` so the patched libusb receives the USB
file descriptor:

```bash
pkg install libusb
./run-fobos.sh                       # run under termux-usb -r -e ./run-fobos.sh <device>
```

The shared Python core implements the Fobos agile protocol directly (USB
`16d0:132e`, rev 2.x/3.x/4.x); see the main documentation for desktop setup.

## 5c. HackRF One

On the **native Android APK** HackRF One (USB `1d50:6089`) works through OTG:
the Kotlin USB layer opens the receiver and passes its fd in `HACKRF_USB_FD`
to the bundled `libhackrfusb.so` (libhackrf 2026.01.3 + libusb 1.0.27). The
Python core then streams 8-bit IQ, supports 1–6000 MHz and 2–20 MS/s, LNA/VGA
gain, bias tee off, IQ recording and the same multi-SDR roles as on desktop.
Only one HackRF receiver at a time is supported on Android; HackRF can be used
together with RTL-SDR, SDRplay and Fobos in the same panorama. The native
HackRF path has not yet been verified on a physical Android phone.

## 6. Autostart (optional)

Termux:Boot (F-Droid) can run a script at boot. Put this in
`~/.termux/boot/sdrscan.sh`:

```bash
#!/data/data/com.termux/files/usr/bin/sh
termux-wake-lock
cd /sdcard/sdrscan/server/android
exec ./run.sh
```

## Limitations

- No systemd; use Termux:Boot or a `nohup` loop.
- Android may kill background processes even with a wake lock on some ROMs.
- Storage: recordings go to the project `data/` folder - keep an eye on free
  space, lower `SDRSCAN_RETENTION_HOURS` if needed.
